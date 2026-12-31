"""Validate CUP2 capacity and optionally exercise an offline image corpus."""
import argparse
import json
import struct
import time
from pathlib import Path

from PIL import Image, ImageOps

from .client import Client
from . import protocol as p


def registry(client):
    data = client.command(p.REGISTRY)
    if len(data) < 4 or len(data) % 4:
        raise ValueError('invalid registry response')
    values = struct.unpack('<' + 'I' * (len(data) // 4), data)
    if values[0] != len(values) - 1:
        raise ValueError('registry count mismatch')
    return list(values[1:])


def wait_registration(client, timeout):
    deadline = time.monotonic() + timeout
    frames=0
    while time.monotonic() < deadline:
        events=client.poll()
        for event in events:
            if event.message_id == p.REGISTRATION:
                if len(event.payload) != 20:
                    raise ValueError('invalid registration event')
                return struct.unpack('<5I', event.payload)
        for event in events:
            if event.message_id == p.RESULT:
                frames += 1
                r=p.parse_result(event.payload)
                terminal_candidate=r['feature_valid'] and r['is_live'] and r['face_score'] >= .7
                if frames < 16 and not terminal_candidate:
                    client.command(p.NEXT_FRAME)
        time.sleep(.02)
    raise TimeoutError('registration event timeout')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--port', required=True, help='CUP2 CDC port, not the COM6 log/flash port')
    ap.add_argument('--expected-capacity', type=int, default=50)
    ap.add_argument('--corpus', type=Path)
    ap.add_argument('--output', type=Path, default=Path('face-capacity-validation'))
    ap.add_argument('--registration-timeout', type=float, default=40)
    ap.add_argument('--clear-before', action='store_true')
    ap.add_argument('--require-full', action='store_true',
                    help='fail unless the final registry contains expected capacity entries')
    args = ap.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    report = {'expected_capacity': args.expected_capacity, 'corpus': [], 'events': []}
    client = Client(args.port)
    try:
        hello = client.command(p.HELLO, struct.pack('<I', p.VERSION))
        if len(hello) != 28:
            raise ValueError('invalid HELLO payload')
        version, capabilities, width, height, capacity, _, _ = struct.unpack('<7I', hello)
        report['hello'] = {'version': version, 'capabilities': capabilities,
                           'width': width, 'height': height, 'capacity': capacity}
        if capacity != args.expected_capacity:
            raise AssertionError(f'capacity {capacity}, expected {args.expected_capacity}')
        report['initial_registry'] = registry(client)
        if args.clear_before:
            client.command(p.DELETE, struct.pack('<I', 0xffffffff))
            report['initial_registry'] = registry(client)
        if args.corpus:
            for image_path in sorted(p for p in args.corpus.rglob('*') if p.is_file()):
                row = {'name': image_path.name}
                try:
                    with Image.open(image_path) as image:
                        pixels = ImageOps.fit(image.convert('L'), (width, height)).tobytes()
                    client.command(p.START)
                    client.command(p.SUBSCRIBE,struct.pack('<I',2))
                    payload = struct.pack('<HH', width, height) + pixels
                    client.command(p.REGISTER_IMAGE, payload)
                    event = wait_registration(client, args.registration_timeout)
                    row.update({'session': event[0], 'status': event[1],
                                'id': event[2], 'count': event[3], 'attempts': event[4]})
                except Exception as exc:
                    row.update({'error': type(exc).__name__ + ': ' + str(exc)})
                report['corpus'].append(row)
                report['events'].append(row)
                try:
                    client.command(p.STOP)
                except Exception as exc:
                    row['stop_error'] = type(exc).__name__ + ': ' + str(exc)
        try:
            report['final_registry'] = registry(client)
        except Exception as exc:
            report['final_registry_error'] = type(exc).__name__ + ': ' + str(exc)
        if 'final_registry' in report:
            from collections import Counter
            report['status_counts'] = dict(Counter(
                row.get('status', 'error') for row in report['corpus']))
            if args.require_full and len(report['final_registry']) != args.expected_capacity:
                report['capacity_error'] = 'final registry did not reach expected capacity'
        (args.output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
        if report.get('capacity_error'):
            raise AssertionError(report['capacity_error'])
        print(json.dumps(report, ensure_ascii=False))
    finally:
        client.close()


if __name__ == '__main__':
    main()
