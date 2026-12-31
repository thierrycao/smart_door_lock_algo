"""Exercise device-owned business workflows; no registry erase or initialization."""
import argparse
from dataclasses import replace
import json
from pathlib import Path
import struct
import time
from PIL import Image, ImageOps
from .client import Client
from . import protocol as p


def reconnect(port, timeout=45):
    # Windows can take longer than 15 s to enumerate CDC after an RTS reset.
    deadline = time.monotonic() + timeout
    while True:
        try:
            return Client(port, timeout=1)
        except (OSError, TimeoutError, RuntimeError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(.2)


def run_business(client, algorithm, action, policy, directory, image=None):
    directory.mkdir(parents=True, exist_ok=True)
    client.command(p.SUBSCRIBE, struct.pack('<I', 3))
    client.poll()
    client.command(p.BIO_BEGIN, policy.encode(algorithm, action))
    if image is not None:
        if client.capabilities & p.CAP_IMAGE_UPLOAD_CHUNKED:
            for chunk in p.encode_image_chunks(client.width, client.height, image):
                client.command(p.REGISTER_IMAGE_CHUNK, chunk)
        else:
            client.command(p.REGISTER_IMAGE, struct.pack('<HH', client.width, client.height) + image)
    deadline = time.monotonic() + policy.timeout_ms / 1000 + 15
    rows = []
    terminal = None
    while time.monotonic() < deadline:
        for event in client.poll():
            row = dict(message_id=event.message_id, sequence=event.sequence)
            if event.message_id == p.BIO_WORKFLOW:
                row.update(p.parse_business(event.payload))
                if row['outcome_name'] not in ('idle', 'running', 'commit'):
                    terminal = row
            elif event.message_id in (0x202, p.PALM_IMAGE):
                info, pixels = p.parse_image(event.payload)
                filename = f'{info[0]}-{info[1]}-{info[2]}.bmp'
                Image.frombytes('L', info[3:], pixels).save(directory / filename)
                row['image'] = filename
            elif event.message_id == p.FACE_RESULT:
                row['result'] = p.parse_result(event.payload)
            elif event.message_id == p.PALM_RESULT:
                row['result'] = p.parse_palm_result(event.payload)
            elif event.message_id == p.PREVIEW_IMAGE:
                continue
            rows.append(row)
        if terminal:
            break
        time.sleep(.01)
    (directory / 'events.json').write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding='utf-8')
    if not terminal:
        raise TimeoutError('device did not emit business terminal event')
    return terminal


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cdc-port', required=True)
    parser.add_argument('--output', type=Path, default=Path('build/biometric-business'))
    parser.add_argument('--palm-image', type=Path)
    parser.add_argument('--reset-port', help='Optional RTS reset port for persistence validation')
    parser.add_argument('--log-port', help='Optional device UART; released while resetting')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    report = {'complete': False, 'checks': {}}
    client = reconnect(args.cdc_port)
    created_id = None
    capture = None
    report['log_captures'] = []
    try:
        if args.log_port:
            from .hardware_smoke import SerialLogCapture
            capture = SerialLogCapture(args.log_port, args.output / 'device.log')
            capture.start()
        assert client.capabilities & p.CAP_DEVICE_WORKFLOW
        assert struct.unpack('<I', client.command(p.BIO_STORAGE))[0] == 0
        policy = replace(p.BusinessPolicy(), max_frames=3, palm_samples=2, timeout_ms=5000)
        for algorithm, name in ((1, 'face'), (2, 'palm')):
            result = run_business(client, algorithm, 2, policy, args.output / (name + '-recognition'))
            assert result['outcome_name'] in ('timeout', 'recognized'), result
            report['checks'][name + '_recognition'] = result
            result = run_business(client, algorithm, 3, policy, args.output / (name + '-empty-image'), bytes(client.width * client.height))
            assert result['outcome_name'] == 'failed', result
            report['checks'][name + '_empty_image'] = result
        if args.palm_image:
            policy = replace(p.BusinessPolicy(), match_threshold=.75, duplicate_threshold=.75)
            with Image.open(args.palm_image) as source:
                pixels = ImageOps.fit(source.convert('L'), (client.width, client.height)).tobytes()
            result = run_business(client, 2, 3, policy, args.output / 'palm-positive-image', pixels)
            assert result['outcome_name'] == 'saved', result
            created_id = result['identity']
            report['created_test_id'] = created_id
            report['checks']['palm_positive_image'] = result
            registry = client.command(p.BIO_REGISTRY, struct.pack('<I', 2))
            ids = struct.unpack('<' + 'I' * (len(registry) // 4), registry)[1:]
            assert created_id in ids
            if args.reset_port:
                import serial
                if capture:
                    report['log_captures'].append(capture.stop())
                    capture = None
                client.close()
                reset = serial.Serial()
                reset.port = args.reset_port
                reset.baudrate = 921600
                reset.dtr = False
                reset.rts = False
                reset.open()
                reset.rts = True
                time.sleep(.1)
                reset.rts = False
                reset.close()
                # Windows may retain the old COM device during USB reset.
                # Opening it before re-enumeration can block in SetCommState.
                time.sleep(2)
                client = reconnect(args.cdc_port)
                if args.log_port:
                    capture = SerialLogCapture(args.log_port, args.output / 'device-after-reset.log')
                    capture.start()
                registry = client.command(p.BIO_REGISTRY, struct.pack('<I', 2))
                ids = struct.unpack('<' + 'I' * (len(registry) // 4), registry)[1:]
                assert created_id in ids
                report['checks']['palm_persistence'] = {'id': created_id, 'restored': True}
            result = run_business(client, 2, 3, policy, args.output / 'palm-duplicate-image', pixels)
            assert result['outcome_name'] == 'failed' and result['template_status'] == 4, result
            report['checks']['palm_duplicate_image'] = result
        report['complete'] = True
    finally:
        if created_id is not None:
            try:
                if client.done:
                    client = reconnect(args.cdc_port, timeout=15)
                client.command(p.BIO_DELETE, struct.pack('<2I', 2, created_id))
                report['deleted_test_id'] = created_id
            except Exception as exc:
                report['cleanup_error'] = str(exc)
                report['complete'] = False
        client.close()
        if capture:
            report['log_captures'].append(capture.stop())
        if any(not item['ok'] for item in report['log_captures']):
            report['complete'] = False
        (args.output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
