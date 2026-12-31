"""Collect host frame timing and optional [PIPE] device timing without changing algorithm settings."""
import argparse
import hashlib
from copy import copy
import json
import math
from pathlib import Path
import re
import statistics
import struct
import time

from .client import Client
from . import protocol as p
from .hardware_smoke import SerialLogCapture


def summarize(values):
    values = sorted(values)
    return dict(n=len(values), mean=statistics.mean(values), median=statistics.median(values),
                p95=values[math.ceil(len(values)*.95)-1], min=values[0], max=values[-1])


def device_stats(path, warmup, host_rows=None):
    text = path.read_text(encoding='utf-8', errors='replace')
    text = re.sub(r'\x1b\[[0-9;]*m', '', text).replace('[ap] ', '')
    groups = {}
    for stage, fields in re.findall(r'\[PIPE\] (\w+) ([^\r\n]*)', text):
        row = {k: int(v) for k, v in re.findall(r'(\w+)=(\d+)', fields)}
        groups.setdefault(stage, []).append(row)
    keys = {(r["session"], r["frame"]) for r in (host_rows or [])[warmup:]}
    stats = {}
    for stage, rows in groups.items():
        # Collection contains only one algorithm session, frame ids start at 1.
        selected = [r for r in rows if r.get('frame', warmup+1) > warmup]
        if keys and stage in ('cp', 'pack', 'usb', 'scene'):
            selected = [r for r in rows if (r.get('session'), r.get('frame')) in keys]
        if stage == 'scene':
            selected = [r for r in selected if r.get('flags', 0) & p.SCENE_VALID]
        if stage in ('rotate', 'camera_copy', 'camera_source'):
            selected = rows[warmup:]
        stats[stage] = {key: summarize([r[key] / 1000 for r in selected if key in r])
                       for key in sorted({k for r in selected for k in r if k.endswith('_us')})}
    return groups, stats



def log_pairing(groups, rows, scene_enabled):
    """Each capture contains one session; AP emits frame ids without a session."""
    from collections import Counter
    expected = {(r['session'], r['frame']) for r in rows}
    result = {}
    stages = ('cp', 'ap', 'scene') if scene_enabled else ('cp', 'ap')
    for stage in stages:
        key = (lambda r: r.get('frame')) if stage == 'ap' else (lambda r: (r.get('session'), r.get('frame')))
        wanted = {frame for _, frame in expected} if stage == 'ap' else expected
        counts = Counter(key(r) for r in groups.get(stage, []))
        result[stage] = dict(expected=len(wanted), matched=sum(counts[k] > 0 for k in wanted),
                             missing=sum(counts[k] == 0 for k in wanted),
                             duplicates=sum(max(0, counts[k]-1) for k in wanted))
    return result


def run(args):
    args.output.mkdir(parents=True, exist_ok=True)
    capture = SerialLogCapture(args.log_port, args.output/'device.log') if args.log_port else None
    report = dict(complete=False, algorithm=args.algorithm, read_timeout=args.read_timeout,
                  images=not args.results_only, poll_ms=args.poll_ms, warmup=args.warmup, rows=[])
    report['scene_enabled'] = args.scene
    scenes = {}
    client = None
    try:
        if capture:
            capture.start()
        client = Client(args.cdc_port)
        client.port.timeout = args.read_timeout
        report['size'] = [client.width, client.height]
        report['capabilities'] = client.capabilities
        report['orientation'] = p.decode_rotation(client.command(p.GET_ROTATION)) if client.capabilities & p.CAP_ALGORITHM_ROTATION else 0
        report['face_config_hex'] = client.command(p.GET_CONFIG).hex()
        if args.firmware:
            report['firmware'] = str(args.firmware)
            report['firmware_sha256'] = hashlib.sha256(args.firmware.read_bytes()).hexdigest()
        if (args.scene or args.image) and not client.capabilities & p.CAP_FACE_SCENE:
            raise RuntimeError('firmware does not support face scene diagnostics')
        mask = 2 if args.results_only else 3
        client.command(p.SUBSCRIBE, struct.pack('<I', mask | (p.SUB_FACE_SCENE if args.scene else 0)))
        if not args.image:
            client.command(p.CAMERA_START)
        client.command(p.START_ALGORITHM if args.algorithm == 'face' else p.PALM_START)
        if args.image:
            from PIL import Image
            with Image.open(args.image) as image:
                pixels = image.convert('L').resize((client.width, client.height), Image.Resampling.BILINEAR).tobytes()
            report['image'] = str(args.image)
            report['input_sha256'] = hashlib.sha256(pixels).hexdigest()
            client.command(p.SCENE_IMAGE, struct.pack('<HH', client.width, client.height) + pixels)
        result_id = p.FACE_RESULT if args.algorithm == 'face' else p.PALM_RESULT
        image_id = 0x202 if args.algorithm == 'face' else p.PALM_IMAGE
        for i in range(args.frames):
            started = time.perf_counter()
            client.command(p.NEXT_FRAME)
            ack = time.perf_counter()
            result_at = image_at = None
            result_key = image_key = None
            targets = 0
            while result_at is None or (not args.results_only and image_at is None):
                if time.perf_counter() - started > 10:
                    raise TimeoutError('missing matching result/image')
                for event in client.poll():
                    now = time.perf_counter()
                    if event.message_id == p.FACE_SCENE:
                        scene = p.parse_face_scene(event.payload)
                        scenes[(scene['session'], scene['frame'])] = scene
                    elif event.message_id == result_id:
                        r = p.parse_result(event.payload) if args.algorithm == 'face' else p.parse_palm_result(event.payload)
                        result_key = (r['session'], r['frame'])
                        result_at = now
                        targets = r['has_face' if args.algorithm == 'face' else 'has_palm']
                    elif event.message_id == image_id:
                        info, pixels = p.parse_image(event.payload)
                        image_key = info[:2]
                        image_at = now
                if result_at is None or (not args.results_only and image_at is None):
                    time.sleep(args.poll_ms / 1000)
            if not args.results_only and image_key != result_key:
                raise ValueError('unpaired frame/result')
            report['rows'].append(dict(session=result_key[0], frame=result_key[1], targets=targets,
                ack_ms=(ack-started)*1000, result_ms=(result_at-started)*1000,
                total_ms=(time.perf_counter()-started)*1000))
        client.command(p.STOP_ALGORITHM if args.algorithm == 'face' else p.PALM_STOP)
        client.command(p.CAMERA_STOP)
        for event in client.poll():
            if event.message_id == p.FACE_SCENE:
                scene = p.parse_face_scene(event.payload)
                scenes[(scene['session'], scene['frame'])] = scene
        report['complete'] = True
    except Exception as exc:
        report['error'] = repr(exc)
        raise
    finally:
        if client:
            client.close()
        if capture:
            # Let the logger drain after the final result before closing UART.
            time.sleep(.5)
            report['log_capture'] = capture.stop()
            report['device_rows'], report['device_ms'] = device_stats(args.output/'device.log', args.warmup, report['rows'])
            report['device_pairing'] = log_pairing(report['device_rows'], report['rows'][args.warmup:], args.scene)
        for row in report['rows']:
            row['scene'] = scenes.get((row['session'], row['frame']))
        selected = report['rows'][args.warmup:]
        valid_scenes = [r['scene'] for r in selected if r['scene'] and r['scene']['flags'] & p.SCENE_VALID]
        report['scene_counts'] = dict(
            measured_frames=len(selected), valid=len(valid_scenes),
            invalid=sum(r['scene'] is not None and not r['scene']['flags'] & p.SCENE_VALID for r in selected),
            missing=sum(r['scene'] is None for r in selected) if args.scene else 0)
        if valid_scenes:
            report['scene_ms'] = summarize([r['analyze_us'] / 1000 for r in valid_scenes])
        if selected:
            report['host_ms'] = {k: summarize([r[k] for r in selected]) for k in ('ack_ms','result_ms','total_ms')}
            report['fps'] = 1000 / report['host_ms']['total_ms']['mean']
        (args.output/'report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k not in ('rows','device_rows')}, indent=2))
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cdc-port', required=True)
    parser.add_argument('--log-port')
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--algorithm', choices=('face','palm'), default='face')
    parser.add_argument('--frames', type=int, default=40)
    parser.add_argument('--warmup', type=int, default=5)
    parser.add_argument('--read-timeout', type=float, default=.05)
    parser.add_argument('--poll-ms', type=float, default=1)
    parser.add_argument('--results-only', action='store_true')
    parser.add_argument('--scene', action='store_true', help='Enable face light analysis and its event')
    parser.add_argument('--compare-scene', action='store_true', help='Alternate disabled/enabled runs')
    parser.add_argument('--rounds', type=int, default=3, help='Pairs of runs for --compare-scene')
    parser.add_argument('--image', type=Path, help='Retain a static GRAY8 input without registration')
    parser.add_argument('--firmware', type=Path, help='Record SHA-256 of the flashed image')
    args = parser.parse_args()
    if args.frames <= args.warmup or args.warmup < 0 or args.read_timeout <= 0 or args.poll_ms <= 0:
        parser.error('require frames > warmup >= 0 and positive timeouts')
    if args.results_only and args.algorithm == 'palm':
        parser.error('current Palm subscription couples results and images')
    if args.algorithm != 'face' and (args.scene or args.compare_scene or args.image):
        parser.error('scene and static profiling require --algorithm face')
    if args.rounds < 1:
        parser.error('rounds must be positive')
    if args.compare_scene:
        runs = []
        for round_index in range(args.rounds):
            for enabled in (False, True):
                current = copy(args)
                current.scene = enabled
                current.output = args.output / f"round-{round_index + 1}-{'on' if enabled else 'off'}"
                runs.append(run(current))
        pairs = []
        for off, on in zip(runs[::2], runs[1::2]):
            pairs.append(dict(
                fps_off=off['fps'], fps_on=on['fps'], fps_delta=on['fps'] - off['fps'],
                result_mean_delta_ms=on['host_ms']['result_ms']['mean'] - off['host_ms']['result_ms']['mean'],
                total_mean_delta_ms=on['host_ms']['total_ms']['mean'] - off['host_ms']['total_ms']['mean'],
                scene_ms=on.get('scene_ms'), scene_counts=on['scene_counts']))
        (args.output / 'comparison.json').write_text(json.dumps(dict(
            complete=all(r['complete'] for r in runs), pairs=pairs), indent=2), encoding='utf-8')
    else:
        run(args)
