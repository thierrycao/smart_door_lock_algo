"""Non-destructive CUP2 2.2 transport, device-log, and algorithm smoke test.

Burning is kept in the repository's explicit flash workflow.
"""
import argparse
import json
import struct
import threading
import time
from pathlib import Path
from . import client, protocol as p


class SerialLogCapture:
    """Capture the dedicated device log UART without blocking the smoke test."""

    def __init__(self, port, path, baudrate=921600):
        self.port_name = port
        self.path = Path(path)
        self.baudrate = baudrate
        self.stop_event = threading.Event()
        self.thread = None
        self.serial = None
        self.error = None
        self.bytes_written = 0

    def start(self):
        import serial

        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.serial = serial.Serial()
        self.serial.port = self.port_name
        self.serial.baudrate = self.baudrate
        self.serial.timeout = .2
        self.serial.dtr = False
        self.serial.rts = False
        self.serial.open()
        self.thread = threading.Thread(target=self._run, name='camera-log-capture', daemon=True)
        self.thread.start()

    def _run(self):
        try:
            with self.path.open('wb') as stream:
                while not self.stop_event.is_set():
                    data = self.serial.read(4096)
                    if data:
                        stream.write(data)
                        stream.flush()
                        self.bytes_written += len(data)
        except Exception as exc:
            if not self.stop_event.is_set():
                self.error = exc

    def stop(self):
        self.stop_event.set()
        if self.serial is not None:
            try:
                self.serial.close()
            except Exception as exc:
                if self.error is None:
                    self.error = exc
        if self.thread is not None:
            self.thread.join(timeout=2)
        return {
            'port': self.port_name,
            'path': str(self.path),
            'bytes': self.bytes_written,
            'ok': self.error is None and self.path.exists(),
            'error': str(self.error) if self.error else None,
        }

def expect_rejected(c, command, payload, status=1):
    try:
        c.command(command, payload)
    except RuntimeError as exc:
        if str(exc) != p.ERRORS[status]:
            raise
    else:
        raise AssertionError('invalid parameter accepted')

def wait_event(c, ids, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for event in c.poll():
            if event.message_id in ids:
                return event
        time.sleep(.01)
    raise TimeoutError(f'missing events: {ids}')

def wait_frame(c, timeout=12, preview=False, on_event=None):
    deadline = time.monotonic() + timeout
    image = None
    result = None
    while time.monotonic() < deadline:
        for event in c.poll():
            if on_event is not None:
                on_event(event)
            if event.message_id in (p.PREVIEW_IMAGE, 0x0202):
                key, pixels = p.parse_image(event.payload)
                if preview and event.message_id == p.PREVIEW_IMAGE:
                    return {'key': key, 'bytes': len(pixels)}
                if event.message_id == 0x0202:
                    image = (key, len(pixels))
            elif event.message_id == p.FACE_RESULT:
                result = p.parse_result(event.payload)
        if (image is not None and result is not None and
                image[0][:2] == (result['session'], result['frame'])):
            return {'key': image[0], 'bytes': image[1], 'result': result}
        time.sleep(.01)
    raise TimeoutError('missing complete frame/result pair')

def wait_palm_frame(c, timeout=12):
    deadline = time.monotonic() + timeout
    images, results = {}, {}
    while time.monotonic() < deadline:
        for event in c.poll():
            if event.message_id == p.PALM_IMAGE:
                key, pixels = p.parse_image(event.payload)
                images[key[:2]] = len(pixels)
            elif event.message_id == p.PALM_RESULT:
                result = p.parse_palm_result(event.payload)
                results[result['session'], result['frame']] = result
        for key in results.keys() & images.keys():
            return results[key], images[key]
        time.sleep(.01)
    raise TimeoutError('missing matching palm image/result pair')


def connect_after_reset(port, timeout=15):
    """Wait for Windows CDC re-enumeration; do not retry protocol rejection."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            return client.Client(port, timeout=1)
        except (OSError, TimeoutError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(.2)

def run(cdc_port, output, flash_port='COM5', log_port='COM5', board='venusa_rd_evb'):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    report = {'board': board, 'cdc_port': cdc_port,
              'flash_port': flash_port, 'log_port': log_port,
              'checks': [], 'complete': False}
    if log_port and log_port.casefold() == cdc_port.casefold():
        raise ValueError('日志串口必须与 USB CDC 端口不同')
    capture = SerialLogCapture(log_port, output / 'device.log') if log_port else None
    log_capture = None
    c = None
    try:
        if capture is not None:
            capture.start()
        c = connect_after_reset(cdc_port)
        report['capabilities'] = c.capabilities
        report['size'] = [c.width, c.height]
        report['checks'].append({'name': 'hello', 'ok': True})
        c.command(p.SUBSCRIBE, struct.pack('<I', 3))
        c.command(p.CAMERA_START)
        wait_event(c, {p.CAMERA_STATE})
        report['checks'].append({'name': 'preview', 'ok': bool(wait_frame(c, preview=True))})
        if c.capabilities & p.CAP_CAMERA_REGISTERS:
            caps = p.parse_camera_register_caps(c.command(p.GET_CAMERA_REG_CAPS))
            assert caps.slave_addr == 0x21 and caps.supports_format(0)
            def reg_read(page, register, format_id=0, address=0x21):
                response = c.command(p.CAMERA_REG_READ, p.encode_camera_register_request(
                    format_id, p.REG_TIMING_IMMEDIATE, address, page, register))
                return p.parse_camera_register_response(response)[-1]
            chip_id = reg_read(0, 0xf0)
            assert chip_id == 0x9d, hex(chip_id)
            raw_values = {control.control_id: reg_read(control.page, control.register)
                          for control in caps.raw_controls if control.supported}
            for control in caps.raw_controls:
                if not control.supported:
                    continue
                payload = p.encode_camera_register_request(
                    0, p.REG_TIMING_IMMEDIATE, caps.slave_addr, control.page,
                    control.register, raw_values[control.control_id])
                echoed = p.parse_camera_register_response(c.command(p.CAMERA_REG_WRITE, payload))[-1]
                assert echoed == raw_values[control.control_id]
            assert reg_read(0, 0xf0) == chip_id
            expect_rejected(c, p.CAMERA_REG_READ,
                            p.encode_camera_register_request(1, p.REG_TIMING_IMMEDIATE,
                                                             caps.slave_addr, 0, 0xf0), status=1)
            expect_rejected(c, p.CAMERA_REG_READ,
                            p.encode_camera_register_request(0, p.REG_TIMING_IMMEDIATE,
                                                             0x22, 0, 0xf0), status=1)
            report['checks'].append({'name': 'camera_register_read_write', 'ok': True,
                                     'chip_id': chip_id, 'raw_values': raw_values})
        c.command(p.START_ALGORITHM)
        for index in range(3):
            c.command(p.NEXT_FRAME)
            frame = wait_frame(c)
            report['checks'].append({'name': f'face_frame_{index + 1}', 'ok': True,
                                     'session_frame': frame['key']})
        time.sleep(.3)
        if any(e.message_id == p.FACE_RESULT for e in c.poll()):
            raise AssertionError('engine advanced without host credit')
        c.command(p.STOP_ALGORITHM)
        face_config = c.command(p.GET_CONFIG)
        for offset in (8, 12, 16, 20, 28, 32, 36):
            invalid = bytearray(face_config)
            struct.pack_into('<I', invalid, offset, 0x7fc00000)
            expect_rejected(c, p.SET_CONFIG, invalid)
        assert c.command(p.GET_CONFIG) == face_config
        report['checks'].append({'name': 'face_nan_rejected', 'ok': True})
        if c.capabilities & p.CAP_PALM:
            previous = c.command(p.GET_PALM_CONFIG)
            for invalid in (b'', b'12345678', struct.pack('<I', 0x7fc00000),
                            struct.pack('<f', float('inf')), struct.pack('<f', 0),
                            struct.pack('<f', -1), struct.pack('<f', 1.1)):
                expect_rejected(c, p.SET_PALM_CONFIG, invalid)
            assert c.command(p.GET_PALM_CONFIG) == previous
            report['checks'].append({'name': 'palm_invalid_config_rejected', 'ok': True})
            c.command(p.SET_PALM_CONFIG, struct.pack('<f', .6))
            assert abs(struct.unpack('<f', c.command(p.GET_PALM_CONFIG))[0] - .6) < 1e-6
            report['checks'].append({'name': 'palm_config_readback', 'ok': True})
            c.command(p.PALM_START)
            expect_rejected(c, p.SET_PALM_CONFIG, struct.pack('<f', .5), status=3)
            palm_session = None
            for index in range(2):
                c.command(p.NEXT_FRAME)
                result, image_bytes = wait_palm_frame(c)
                if palm_session is None:
                    palm_session = result['session']
                if result['session'] != palm_session or result['frame'] != index + 1:
                    raise AssertionError('uncorrelated palm result')
                report['checks'].append({'name': f'palm_frame_{index + 1}', 'ok': True,
                                         'result': result, 'image_bytes': image_bytes})
            time.sleep(.3)
            if any(e.message_id == p.PALM_RESULT for e in c.poll()):
                raise AssertionError('palm engine advanced without host credit')
            report['checks'].append({'name': 'palm_credit', 'ok': True})
            c.command(p.PALM_STOP)
            c.command(p.SET_PALM_CONFIG, previous)
            c.command(p.CAMERA_START)
            c.command(p.START_ALGORITHM)
            c.command(p.NEXT_FRAME)
            wait_frame(c)
            report['checks'].append({'name': 'face_after_palm', 'ok': True})
            c.command(p.STOP_ALGORITHM)
        c.command(p.CAMERA_STOP)
        report['complete'] = True
    finally:
        if c is not None:
            c.close()
        if capture is not None:
            log_capture = capture.stop()
            report['log_capture'] = log_capture
            report['checks'].append({'name': 'log_capture', **log_capture})
            if not log_capture['ok']:
                report['complete'] = False
        (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    if log_capture is not None and not log_capture['ok']:
        raise RuntimeError(f"日志采集失败：{log_capture['error'] or log_capture['path']}")
    return report

if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--board', default='venusa_rd_evb')
    ap.add_argument('--cdc-port', required=True)
    ap.add_argument('--flash-port', default='COM5')
    ap.add_argument('--log-port', default='COM5')
    ap.add_argument('--output', required=True)
    args = ap.parse_args()
    run(args.cdc_port, args.output, args.flash_port, args.log_port, args.board)
