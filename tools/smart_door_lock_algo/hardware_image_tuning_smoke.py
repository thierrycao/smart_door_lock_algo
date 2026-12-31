"""Verify assessment continuity, manual actuation ownership and register readback.

With --expect-automatic validates the product's three-register five-level table.
Otherwise requires observation-only firmware. Never writes registry templates.
"""
import argparse
import json
import re
import struct
import time
from pathlib import Path
from . import protocol as p
from .client import Client
from .hardware_smoke import SerialLogCapture, wait_frame


def register(c, page, address, value=None):
    cmd = p.CAMERA_REG_READ if value is None else p.CAMERA_REG_WRITE
    payload = p.encode_camera_register_request(0, p.REG_TIMING_IMMEDIATE, 0x21,
                                               page, address, 0 if value is None else value)
    return p.parse_camera_register_response(c.command(cmd, payload))[-1]


def distribution(values):
    if not values:
        return {'n': 0}
    values = sorted(values)
    return dict(n=len(values), mean=sum(values)/len(values),
                p95=values[min(len(values)-1, (95*len(values)+99)//100-1)], max=max(values))


def run(args):
    args.output.mkdir(parents=True, exist_ok=True)
    report = {'complete': False, 'board': 'venusa_rd_evb', 'phases': []}
    log = SerialLogCapture(args.log_port, args.output/'device.log')
    c = None
    original = None
    addresses = [(0, 0xd5), (1, 0x13), (1, 0x21), (1, 0x22)]
    table = [[0x80+0x1c*i, 0xc0+0x0c*i, 0x60+0x24*i] for i in range(5)]
    observations = []
    def collect(event):
        if event.message_id == p.IMAGE_TUNING:
            observations.append(p.parse_image_tuning(event.payload))
    try:
        log.start()
        c = Client(args.cdc_port)
        report['size'] = [c.width, c.height]
        registry_before = c.command(p.BIO_REGISTRY, struct.pack('<I', p.ALGO_FACE))
        c.command(p.CAMERA_START)
        original = [register(c, *addr) for addr in addresses]
        report['registers_before'] = original
        c.command(p.SUBSCRIBE, struct.pack('<I', 3))  # No scene subscription.
        c.command(p.START_ALGORITHM)
        for phase in ('manual_before_first_frame', 'observe_unsubscribed', 'manual_takeover', 'new_session'):
            if phase in ('manual_before_first_frame', 'manual_takeover'):
                c.command(p.SUBSCRIBE, struct.pack('<I', 7))
                # A real (small) parameter change must preserve assessment.
                manual_values = [register(c, *addr) for addr in addresses]
                manual_values[1] ^= 1
                register(c, 1, 0x13, manual_values[1])
                report['manual_values'] = manual_values
            elif phase in ('observe_unsubscribed', 'new_session'):
                c.command(p.STOP_ALGORITHM)
                c.command(p.START_ALGORITHM)
                c.command(p.SUBSCRIBE, struct.pack('<I', 3 if phase == 'observe_unsubscribed' else 7))
            rows = []
            observation_begin = len(observations)
            start = time.monotonic()
            for _ in range(args.frames):
                c.command(p.NEXT_FRAME)
                before_count = len(observations)
                item = wait_frame(c, on_event=collect)
                if args.expect_automatic and len(rows) == 0 and phase not in ('manual_before_first_frame', 'manual_takeover'):
                    assert [register(c, *a) for a in addresses[1:]] == table[2], 'session did not apply level 0'
                if len(observations) > before_count:
                    latest = observations[-1]
                    values = [register(c, *addr) for addr in addresses]
                    latest['readback'] = values
                    if phase in ('manual_before_first_frame', 'manual_takeover'):
                        assert latest['mode'] == 2, 'manual mode not reported'
                        assert values == manual_values, 'automatic writes overwrote manual settings'
                    elif args.expect_automatic:
                        assert latest['mode'] == 1, 'automatic mode not reported'
                        assert values[1:] == table[latest['level']+2], 'reported level differs from sensor registers'
                    assert values[0] == original[0], 'ladder changed P0:D5'

                rows.append({'session': item['key'][0], 'frame': item['key'][1],
                             'face': item['result']['has_face']})
            report['phases'].append(dict(name=phase, frames=rows,
                fps=len(rows)/(time.monotonic()-start), observations=observations[observation_begin:] ))
        c.command(p.STOP_ALGORITHM)
        report['registers_after'] = [register(c, *addr) for addr in addresses]
        if not args.expect_automatic:
            # The manual phase intentionally changed target Y; restarting an
            # observation-only session must not write it back.
            assert report['registers_after'] == manual_values
        report['registry_unchanged'] = registry_before == c.command(p.BIO_REGISTRY, struct.pack('<I', p.ALGO_FACE))
        assert report['registry_unchanged']
    except Exception as exc:
        report['error'] = repr(exc)
        raise
    finally:
        if c:
            try:
                c.command(p.STOP_ALGORITHM)
                if original is not None:
                    restore = [original[0]] + (table[2] if args.expect_automatic else original[1:])
                    for addr, value in zip(addresses, restore):
                        register(c, *addr, value)
                    report['restored_registers'] = [register(c, *addr) for addr in addresses]
                    assert report['restored_registers'] == restore
                c.command(p.CAMERA_STOP)
            finally:
                c.close()
        report['log'] = log.stop()
        (args.output/'report.json').write_text(json.dumps(report, indent=2))
    text = (args.output/'device.log').read_text(errors='replace')
    rows = [dict(re.findall(r'(\w+)=(-?\d+)', line))
            for line in text.splitlines() if '[PIPE] tuning session=' in line]
    rows = [{k: int(v) for k, v in row.items()} for row in rows]
    report['tuning_samples'] = rows
    report['analysis_us'] = distribution([r['analyze_us'] for r in rows])
    report['decision_us'] = distribution([r['decision_us'] for r in rows])
    report['register_smoke'] = [dict(re.findall(r'(\w+)=([^\s\x1b]+)', line))
                               for line in text.splitlines() if 'register_smoke level=' in line]
    try:
        assert report['log']['ok']
        assert ('automatic=1' if args.expect_automatic else 'automatic=0') in text
        for phase in report['phases']:
            keys = {(r['session'], r['frame']) for r in phase['frames']}
            matching = [r for r in rows if (r['session'], r['frame']) in keys]
            phase['samples'] = len(matching)
            assert matching, 'scheduled observations missing, including manual mode'
            if phase['name'] != 'observe_unsubscribed':
                assert phase['observations'], 'assessment events missing from USB'
            if phase['name'] in ('manual_before_first_frame', 'manual_takeover'):
                assert all(r['switched'] == 0 for r in matching), 'manual phase switched levels'
                assert all(r['mode'] == 2 for r in phase['observations'])
        if args.expect_register_smoke:
            assert [int(r['level']) for r in report['register_smoke']] == [-2, -1, 0, 1, 2]
            assert all(int(r['result']) == 0 for r in report['register_smoke'])
            assert 'register_smoke restored=1' in text
        assert not re.search(r'HardFault|assert failed|panic|stack overflow', text, re.I)
        report['complete'] = True
    finally:
        (args.output/'report.json').write_text(json.dumps(report, indent=2))
    print(json.dumps({k:v for k,v in report.items() if k not in ('phases','tuning_samples')}, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cdc-port', required=True)
    parser.add_argument('--log-port', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--frames', type=int, default=120)
    parser.add_argument('--expect-register-smoke', action='store_true')
    parser.add_argument('--expect-automatic', action='store_true')
    run(parser.parse_args())
