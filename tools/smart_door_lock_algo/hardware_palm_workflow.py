"""Run one operator-assisted palm workflow, retaining images, events and COM5 logs."""
import argparse
from collections import Counter
import json
import struct
from pathlib import Path

from .client import Client
from .hardware_business_smoke import run_business
from .hardware_smoke import SerialLogCapture
from . import protocol as p


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cdc-port', required=True)
    parser.add_argument('--log-port', default='COM5')
    parser.add_argument('--action', choices=('register', 'recognize'), required=True)
    parser.add_argument('--hand', choices=('left', 'right'), required=True)
    parser.add_argument('--expect', choices=('saved', 'recognized', 'duplicate', 'timeout'), required=True)
    parser.add_argument('--min-area-ratio', type=float, default=.30)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    capture = SerialLogCapture(args.log_port, args.output / 'device.log')
    client = None
    report = dict(board='venusa_rd_evb', cdc_port=args.cdc_port, log_port=args.log_port,
                  expected_hand=args.hand, expected_outcome=args.expect, complete=False)
    try:
        capture.start()
        client = Client(args.cdc_port)
        if not client.capabilities & p.CAP_PALM_DETAILS:
            raise RuntimeError('Firmware does not support palm details')
        client.command(p.SET_PALM_AREA, struct.pack('<f', args.min_area_ratio))
        report['minimum_area_ratio'] = struct.unpack('<f', client.command(p.GET_PALM_AREA))[0]
        policy = p.BusinessPolicy(max_frames=1000, palm_samples=12, match_threshold=.65,
                                  duplicate_threshold=.75, palm_minimum_score=.7)
        report['terminal'] = run_business(client, p.ALGO_PALM,
            1 if args.action == 'register' else 2, policy, args.output)
        rows = json.loads((args.output / 'events.json').read_text(encoding='utf-8'))
        report['reasons'] = dict(Counter(row['palm_reason'] for row in rows if 'palm_reason' in row))
        side = 1 if args.hand == 'left' else 2
        report['hands'] = dict(Counter(row['result']['hand_side'] for row in rows
                                     if 'result' in row and row['result'].get('has_palm')))
        terminal = report['terminal']
        actual = 'duplicate' if terminal['outcome_name'] == 'failed' and terminal['template_status'] == 4 else terminal['outcome_name']
        report['complete'] = (actual == args.expect and not terminal['error'] and
            (args.expect == 'timeout' or terminal['hand_side'] == side))
    finally:
        if client:
            client.close()
        report['log_capture'] = capture.stop()
        report['complete'] &= report['log_capture']['ok']
        (args.output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=False))
    if not report['complete']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
