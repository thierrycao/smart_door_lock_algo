"""Measure the actual Workbench event loop without altering its polling/credit policy."""
import argparse
import hashlib
from copy import copy
import json
import os
from pathlib import Path
import statistics
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6 import QtWidgets as Q
from .gui import Workbench
from .hardware_smoke import SerialLogCapture
from .profile_pipeline import summarize


def run(args):
    app = Q.QApplication.instance() or Q.QApplication([])
    window = Workbench()
    window.scene_enabled = args.scene
    window.speech.mute(True)
    window.show()
    rows, seen = [], set()
    active = 0
    original = window.show_frame

    def timed_show(key, gray, result):
        start = time.monotonic()
        requested = window.frame_requested_at
        original(key, gray, result)
        identity = (active, *key)
        if active and result and window.last_key == key and identity not in seen:
            seen.add(identity)
            rows.append(dict(algorithm=active, session=key[0], frame=key[1], received_at=start,
                             frame_ms=(start-requested)*1000, render_ms=(time.monotonic()-start)*1000,
                             targets=result.get('has_face', result.get('has_palm')),
                             scene=window.scene_frames.get(key[:2]),
                             scene_display=window.result_labels['scene_time'].text()))
    window.show_frame = timed_show

    def wait(predicate, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.processEvents()
            if predicate():
                return
            time.sleep(.001)
        raise TimeoutError(window.log.toPlainText())

    def click(button):
        if not button.isEnabled():
            raise RuntimeError('Disabled button: ' + button.text())
        button.click()
        wait(lambda: window.pending is None and window.business_action is None)

    args.output.mkdir(parents=True, exist_ok=True)
    capture = SerialLogCapture(args.log_port, args.output/'device.log') if args.log_port else None
    algorithms = {'face': (1,), 'palm': (2,), 'both': (1, 2)}[args.algorithm]
    report = dict(complete=False, rows=rows, warmup=args.warmup, scene_enabled=args.scene)
    if args.firmware:
        report['firmware_sha256'] = hashlib.sha256(args.firmware.read_bytes()).hexdigest()
    try:
        if capture:
            capture.start()
        window.port.setCurrentText(args.cdc_port)
        click(window.connect_button)
        report['size'] = [window.width, window.height]
        report['orientation'] = window.rotation_applied
        click(window.preview_button)
        wait(lambda: window.gray is not None)
        for algorithm in algorithms:
            window.algorithm_buttons.button(algorithm).setChecked(True)
            wait(lambda: window.pending is None)
            active = algorithm
            click(window.algorithm_start)
            wait(lambda: sum(r['algorithm'] == algorithm for r in rows) >= args.frames, args.frames*2+20)
            window.grab().save(str(args.output / f'gui-{algorithm}.png'))
            active = 0
            click(window.algorithm_stop)
        click(window.disconnect_button)
        report['complete'] = True
    finally:
        (args.output/'gui.log').write_text(window.log.toPlainText(), encoding='utf-8')
        window.close()
        app.processEvents()
        if capture:
            report['log_capture'] = capture.stop()
        for algorithm in algorithms:
            selected = [r for r in rows if r['algorithm'] == algorithm][args.warmup:]
            if len(selected) < 2:
                continue
            times = [r['received_at'] for r in selected]
            interval = statistics.mean((b-a)*1000 for a, b in zip(times, times[1:]))
            valid = [r['scene']['analyze_us']/1000 for r in selected
                     if r.get('scene') and r['scene']['flags'] & 1]
            report[str(algorithm)] = dict(n=len(selected), fps=1000/interval,
                scene_ms=summarize(valid) if valid else None,
                scene_missing=sum(r.get('scene') is None for r in selected) if args.scene and algorithm == 1 else 0,
                interval_ms=summarize([(b-a)*1000 for a, b in zip(times, times[1:])]),
                request_to_render_ms=summarize([r['frame_ms'] for r in selected]),
                mean_interval_ms=interval, mean_request_to_render_ms=statistics.mean(r['frame_ms'] for r in selected),
                mean_render_ms=statistics.mean(r['render_ms'] for r in selected), targets=sum(r['targets'] for r in selected))
        (args.output/'report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in report.items() if k != 'rows'}, indent=2))
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cdc-port', required=True)
    parser.add_argument('--log-port')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--frames', type=int, default=40)
    parser.add_argument('--warmup', type=int, default=5)
    parser.add_argument('--algorithm', choices=('face', 'palm', 'both'), default='both')
    parser.add_argument('--scene', action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument('--compare-scene', action='store_true')
    parser.add_argument('--rounds', type=int, default=3)
    parser.add_argument('--firmware', type=Path)
    args = parser.parse_args()
    if args.warmup < 0 or args.frames < args.warmup + 2:
        parser.error('require at least two measured frames after warmup')
    if args.rounds < 1:
        parser.error('rounds must be positive')
    if args.compare_scene:
        reports = []
        for round_index in range(args.rounds):
            for enabled in (False, True):
                current = copy(args)
                current.scene = enabled
                current.output = args.output / f"round-{round_index + 1}-{'on' if enabled else 'off'}"
                reports.append(run(current))
        (args.output / 'comparison.json').write_text(json.dumps(
            [{k: v for k, v in report.items() if k != 'rows'} for report in reports], indent=2))
    else:
        run(args)
