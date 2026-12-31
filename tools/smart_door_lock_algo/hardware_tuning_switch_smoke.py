"""Exercise the runtime tuning switch on live camera frames and read back registers.

Temporarily lowers exposure/brightness to obtain a repeatable dark input. Restores
camera settings, enables automatic tuning, and stops both algorithms on exit.
Never registers or deletes biometric templates.
"""
import argparse
import json
from pathlib import Path
import re
import struct
import time

from . import protocol as p
from .client import Client
from .hardware_image_tuning_smoke import register
from .hardware_smoke import SerialLogCapture, expect_rejected


def run(args):
    args.output.mkdir(parents=True, exist_ok=True)
    report = dict(complete=False, phases=[])
    capture = SerialLogCapture(args.log_port, args.output / 'device.log')
    client = None
    original = None
    addresses = [(1, 0x13), (1, 0x21), (1, 0x22)]
    table = [[0x80 + 0x1c*i, 0xc0 + 0x0c*i, 0x60 + 0x24*i] for i in range(5)]

    def save():
        (args.output / 'report.json').write_text(json.dumps(report, indent=2))

    def values():
        return [register(client, *a) for a in addresses]

    def enabled(value):
        client.command(p.SET_IMAGE_TUNING, p.encode_image_tuning_enabled(value))
        assert p.decode_image_tuning_enabled(client.command(p.GET_IMAGE_TUNING)) == value

    def collect(name, algorithm, seconds, mode, fixed=None):
        row = dict(name=name, algorithm=algorithm, observations=[], frames=0, targets=0)
        report['phases'].append(row)
        deadline = time.monotonic() + seconds
        result_id = p.FACE_RESULT if algorithm == p.ALGO_FACE else p.PALM_RESULT
        image_id = 0x202 if algorithm == p.ALGO_FACE else p.PALM_IMAGE
        while time.monotonic() < deadline:
            client.command(p.NEXT_FRAME)
            frame_deadline = time.monotonic() + 12
            result = image_key = None
            samples = []
            while result is None or image_key != (result['session'], result['frame']):
                if time.monotonic() >= frame_deadline:
                    raise TimeoutError(f'{name}: incomplete frame')
                for event in client.poll():
                    if event.message_id == p.IMAGE_TUNING:
                        samples.append(p.parse_image_tuning(event.payload))
                    elif event.message_id == result_id:
                        result = (p.parse_result if algorithm == p.ALGO_FACE else p.parse_palm_result)(event.payload)
                    elif event.message_id == image_id:
                        key, _ = p.parse_image(event.payload)
                        image_key = key[:2]
                time.sleep(.002)
            row['frames'] += 1
            row['targets'] += bool(result['has_face' if algorithm == p.ALGO_FACE else 'has_palm'])
            for sample in samples:
                sample['readback'] = values()
                row['observations'].append(sample)
                assert sample['mode'] == mode, (name, sample)
                assert sample['failures'] == 0, (name, sample)
                if fixed is not None:
                    assert sample['readback'] == fixed, (name, sample)
                elif mode == 1:
                    assert sample['readback'] == table[sample['level'] + 2], (name, sample)
        row['registers_after'] = values()
        assert row['observations'], f'{name}: missing tuning observations'
        if fixed is not None:
            assert row['registers_after'] == fixed
            assert len({o['switches'] for o in row['observations']}) == 1
        save()
        print(json.dumps({k: v for k, v in row.items() if k != 'observations'}), flush=True)
        return row

    try:
        capture.start()
        client = Client(args.cdc_port)
        report.update(size=[client.width, client.height], capabilities=hex(client.capabilities))
        assert client.capabilities & p.CAP_IMAGE_TUNING_CONTROL
        report['default_enabled'] = p.decode_image_tuning_enabled(client.command(p.GET_IMAGE_TUNING))
        assert report['default_enabled'], 'run this check after firmware reset'
        before = [client.command(p.BIO_REGISTRY, struct.pack('<I', a)) for a in (1, 2)]
        client.command(p.CAMERA_START)
        controls = p.parse_camera_controls(client.command(p.GET_CAMERA_CONTROLS))
        original = dict(brightness=register(client, 0, 0xd5),
                        exposure=next(c.current for c in controls if c.control_id == p.CAMERA_EXPOSURE))
        report['camera_before'] = original
        client.command(p.SUBSCRIBE, struct.pack('<I', 7))
        client.command(p.START_ALGORITHM)
        collect('default_auto', 1, 5, 1)

        for command, payload in ((p.SET_IMAGE_TUNING, b''),
                                 (p.SET_IMAGE_TUNING, struct.pack('<I', 2)),
                                 (p.GET_IMAGE_TUNING, bytes(4))):
            expect_rejected(client, command, payload)
        assert p.decode_image_tuning_enabled(client.command(p.GET_IMAGE_TUNING))
        report['invalid_commands_rejected'] = True

        enabled(False)
        fixed = values()
        collect('face_disabled_live', 1, 5, 0, fixed)
        client.command(p.STOP_ALGORITHM)
        # Settings outside the ladder provide a dark physical camera input.
        client.command(p.SET_CAMERA_CONTROL, p.encode_camera_control(p.CAMERA_EXPOSURE, 1))
        register(client, 0, 0xd5, 0x80)
        client.command(p.START_ALGORITHM)
        dark = collect('face_disabled_restart_dark', 1, 6, 0, fixed)
        assert any(o['valid'] and o['advice'] == 1 for o in dark['observations']), 'input did not become dark'
        enabled(True)
        active = collect('face_reenabled_dark', 1, 8, 1)
        assert max(o['switches'] for o in active['observations']) > 1, 'no automatic step after initial level'

        register(client, 1, 0x13, values()[0] ^ 1)
        manual = values()
        collect('manual_observation', 1, 3, 2, manual)
        enabled(True)
        collect('manual_reenabled', 1, 5, 1)
        client.command(p.STOP_ALGORITHM)

        enabled(False)
        fixed = values()
        client.command(p.PALM_START)
        collect('palm_disabled_dark', 2, 5, 0, fixed)
        enabled(True)
        palm = collect('palm_reenabled_dark', 2, 8, 1)
        assert max(o['switches'] for o in palm['observations']) > 1
        client.command(p.STOP_ALGORITHM)
        after = [client.command(p.BIO_REGISTRY, struct.pack('<I', a)) for a in (1, 2)]
        report['registry_unchanged'] = before == after
        assert report['registry_unchanged']
        report['checks_passed'] = True
    except Exception as exc:
        report['error'] = repr(exc)
        raise
    finally:
        if client:
            try:
                client.command(p.STOP_ALGORITHM)
                if original:
                    client.command(p.SET_CAMERA_CONTROL,
                                   p.encode_camera_control(p.CAMERA_EXPOSURE, original['exposure']))
                    register(client, 0, 0xd5, original['brightness'])
                enabled(True)
                client.command(p.CAMERA_STOP)
                report['cleanup_ok'] = True
            except Exception as exc:
                report['cleanup_error'] = repr(exc)
            client.close()
        report['log'] = capture.stop()
        save()
    log = (args.output / 'device.log').read_text(errors='replace')
    report['fatal_log_errors'] = re.findall(r'HardFault|assert failed|panic|stack overflow', log, re.I)
    assert not report['fatal_log_errors']
    assert report['cleanup_ok'] and report['log']['ok']
    report['complete'] = True
    save()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cdc-port', required=True)
    parser.add_argument('--log-port', required=True)
    parser.add_argument('--output', type=Path, required=True)
    run(parser.parse_args())
