"""Verify CUP2 detect thresholds on hardware, preserving the original config."""
import argparse
import json
import math
from pathlib import Path
import re
import struct
import threading
import time

from . import protocol as p
from .client import Client
from .hardware_smoke import wait_frame


PARAM_RE = re.compile(rb'params\[\d+\]\s+(10001|10002)\s*=\s*([0-9.eE+-]+)')


class ManualRecoveryRequired(RuntimeError):
    """Raised when temporary configuration could not be restored."""


def parse_parameter_log(data):
    """Return the last OUT/PRO threshold values reported by the AP."""
    values = {}
    for key, raw in PARAM_RE.findall(data):
        try:
            values[int(key)] = float(raw)
        except ValueError:
            continue
    return values


class DebugCapture:
    def __init__(self, port, target):
        self.port = port
        self.target = Path(target)
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.started = False

    def _run(self):
        import serial
        try:
            with serial.Serial(self.port, 921600, timeout=.2, dsrdtr=False, rtscts=False) as device, \
                    self.target.open('wb') as log:
                device.dtr = False
                device.rts = False
                device.reset_input_buffer()
                while not self.stop_event.is_set():
                    data = device.read(65536)
                    if data:
                        log.write(data)
                        log.flush()
        except Exception as exc:
            self.target.with_suffix('.error.txt').write_text(repr(exc), encoding='utf-8')

    def start(self):
        self.started = True
        self.thread.start()

    def stop(self):
        if not self.started:
            return
        self.stop_event.set()
        self.thread.join(timeout=3)


def _serial_candidates(debug_port, preferred=None):
    import serial.tools.list_ports
    names = [item.device for item in serial.tools.list_ports.comports() if item.device != debug_port]
    if preferred in names:
        names.remove(preferred)
        names.insert(0, preferred)
    return names


def discover_client(debug_port, preferred=None, timeout=0):
    deadline = time.monotonic() + max(timeout, 0)
    errors = []
    while True:
        for port in _serial_candidates(debug_port, preferred):
            try:
                return port, Client(port, handshake_timeout=1)
            except Exception as exc:
                errors.append(f'{port}: {exc!r}')
                # Windows CDC may briefly accept a handle and then fail to
                # configure it during re-enumeration.
                time.sleep(.25)
        if time.monotonic() >= deadline:
            detail = '; '.join(errors[-6:]) or 'no serial port except the debug port'
            raise TimeoutError(f'CUP2 2.2 CDC not found: {detail}')
        time.sleep(.5)


def reboot_debug_port(port):
    import serial
    with serial.Serial(port, 921600, timeout=.2, dsrdtr=False, rtscts=False) as device:
        device.dtr = False
        device.rts = False
        device.write(b'reboot\r')
        device.flush()


def config_values(client):
    values = p.CONFIG.unpack(client.command(p.GET_CONFIG))
    p.checked_config(values, client.height)
    return values


def ensure_stopped(client):
    status = struct_unpack_status(client)
    if status[0] != 0:
        client.command(p.STOP)
        status = struct_unpack_status(client)
    if status[0] != 0:
        raise RuntimeError(f'algorithm did not stop: state={status[0]} error={status[4]}')
    return status


def struct_unpack_status(client):
    return struct.unpack('<5I', client.command(p.STATUS))


def test_config(original, value, height):
    updated = list(original)
    updated[9] = float(value)
    # CUP2 stores IEEE754 binary32; normalize the expected value before exact
    # readback comparisons so 0.37 does not remain a binary64 approximation.
    return p.CONFIG.unpack(p.checked_config(updated, height))


def _restore(client, original):
    ensure_stopped(client)
    client.command(p.SET_CONFIG, p.checked_config(original, client.height))
    restored = config_values(client)
    if restored != tuple(original):
        raise RuntimeError(f'config restore mismatch: expected {original}, got {restored}')
    return restored


def run(port, debug_port, value, output, reboot_timeout):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise ValueError('threshold must be finite and within 0.0..1.0')
    report = dict(
        protocol='2.2',
        requested_value=value,
        initial_port=port,
        debug_port=debug_port,
        checks=[],
        complete=False,
        result='running',
        restore_state='not_started',
        manual_recovery_required=False,
    )
    client = None
    capture = None
    applied = False
    original = None
    expected = None
    restore_failure = None
    try:
        # Opening the CH343 control lines can reset the board. Own the log port
        # first, then wait for the CUP2 CDC to finish re-enumerating.
        capture = DebugCapture(debug_port, output / 'device.log')
        capture.start()
        time.sleep(1)
        port, client = discover_client(debug_port, preferred=port, timeout=10)
        report['initial_port'] = port
        original = config_values(client)
        report['original_config'] = list(original)
        report['original_status'] = list(ensure_stopped(client))
        expected = test_config(original, value, client.height)
        report['test_config'] = list(expected)

        payload = p.checked_config(expected, client.height)
        # SET_CONFIG may be persisted even when its response is lost. Mark the
        # edit before sending so finally still attempts to restore the config.
        applied = True
        report['restore_state'] = 'pending'
        client.command(p.SET_CONFIG, payload)
        readback = config_values(client)
        if readback != expected:
            raise RuntimeError(f'config readback mismatch: expected {expected}, got {readback}')
        report['checks'].append(dict(name='config_readback', value=list(readback)))

        client.command(p.SUBSCRIBE, struct.pack('<I', 1 | 2))
        client.command(p.CAMERA_START)
        client.command(p.START)
        client.command(p.NEXT_FRAME)
        report['checks'].append(dict(name='algorithm_frame', value=wait_frame(client)))
        client.command(p.STOP)
        client.command(p.CAMERA_STOP)
        time.sleep(.3)
        client.close()
        client = None
        capture.stop()
        log_data = (output / 'device.log').read_bytes()
        params = parse_parameter_log(log_data)
        report['parameter_log'] = params
        if 10001 not in params or 10002 not in params:
            raise RuntimeError(f'missing PARAM logs: {params}')
        if not (math.isclose(params[10001], value, abs_tol=1e-5) and
                math.isclose(params[10002], value, abs_tol=1e-5)):
            raise RuntimeError(f'PARAM values do not match {value}: {params}')
        report['checks'].append(dict(name='engine_params', value=params))

        reboot_debug_port(debug_port)
        time.sleep(2)
        reconnected_port, client = discover_client(debug_port, preferred=port, timeout=reboot_timeout)
        report['reconnected_port'] = reconnected_port
        persisted = config_values(client)
        if persisted != expected:
            raise RuntimeError(f'persisted config mismatch: expected {expected}, got {persisted}')
        report['persisted_config'] = list(persisted)
        report['checks'].append(dict(name='reboot_persistence', value=list(persisted)))

        restored = _restore(client, original)
        applied = False
        report['restore_state'] = 'restored'
        report['restored_config'] = list(restored)
        report['checks'].append(dict(name='config_restored', value=list(restored)))
        report['complete'] = True
        return report
    finally:
        if capture is not None:
            capture.stop()
        if applied and original is not None:
            restore_errors = []
            report['restore_state'] = 'restoring'
            for attempt in range(2):
                try:
                    if client is None:
                        _, client = discover_client(debug_port, preferred=port, timeout=5)
                    report['restored_config'] = list(_restore(client, original))
                    report['restore_state'] = 'restored'
                    break
                except Exception as exc:
                    restore_errors.append(repr(exc))
                    if client is not None:
                        try:
                            client.close()
                        except Exception:
                            pass
                        client = None
                    if attempt == 0:
                        time.sleep(1)
            else:
                report['restore_state'] = 'manual_required'
                report['manual_recovery_required'] = True
                report['restore_error'] = '; '.join(restore_errors)
                report['restore_errors'] = restore_errors
                report['manual_recovery'] = {
                    'debug_port': debug_port,
                    'cup2_port_hint': port,
                    'original_config': list(original),
                    'temporary_config': list(expected) if expected is not None else None,
                    'action': (
                        'Reconnect the CUP2 CDC, set original_config with SET_CONFIG, '
                        'and verify it with GET_CONFIG before reusing the device.'
                    ),
                }
                restore_failure = ManualRecoveryRequired(
                    f'manual recovery required on {debug_port}; see {output / "report.json"}'
                )
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        if restore_failure is not None:
            report['result'] = 'manual_recovery_required'
        elif report['complete']:
            report['result'] = 'passed'
        else:
            report['result'] = 'failed'
        (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        if restore_failure is not None:
            raise restore_failure


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', help='initial CUP2 CDC; omitted means automatic discovery')
    parser.add_argument('--debug-port', required=True, help='CH343 flash/log port, for example COM5')
    parser.add_argument('--value', type=float, default=.37, help='temporary threshold in 0.0..1.0')
    parser.add_argument('--output', type=Path, default=Path('face-threshold-validation'))
    parser.add_argument('--reboot-timeout', type=float, default=20)
    args = parser.parse_args()
    report = run(args.port, args.debug_port, args.value, args.output, args.reboot_timeout)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
