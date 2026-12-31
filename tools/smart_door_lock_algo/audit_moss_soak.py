"""Audit the 30-minute alternating-engine soak; positive accuracy is a separate gate."""
import argparse
import hashlib
import json
from pathlib import Path
import re


def audit(directory):
    report = json.loads((directory / 'report.json').read_text(encoding='utf-8'))
    raw = (directory / 'device.log').read_bytes()
    log = raw.decode('utf-8', errors='replace')
    sessions = report['sessions']
    failures = []
    if not report.get('complete') or not report.get('log_capture', {}).get('ok'):
        failures.append('producer did not complete with a valid log capture')
    if report['elapsed_seconds'] < 1800 or report['switches'] < 100:
        failures.append('less than 30 minutes or 100 switches')
    if report['switches'] != len(sessions) - 1:
        failures.append('switch count differs from completed sessions')
    for index, session in enumerate(sessions):
        if session['algorithm'] != ('face' if index % 2 == 0 else 'palm') or session['frames'] <= 0:
            failures.append('invalid alternating session at index ' + str(index))
    for kind in ('face', 'palm'):
        if sum(s['frames'] for s in sessions if s['algorithm'] == kind) != report[kind + '_frames']:
            failures.append(kind + ' frame accounting mismatch')
    if report['frames'] != report['face_frames'] + report['palm_frames']:
        failures.append('total frame accounting mismatch')
    errors = [line for line in log.splitlines() if re.search(
        r'\bE/|\b(?:error|assert|fault|panic|exception)\b|stack overflow|alloc.*fail|DMA.*timeout', line, re.I)]
    if errors:
        failures.append('abnormal device log lines require investigation')
    ap = [tuple(map(int, item)) for item in re.findall(r'AP PSRAM heap: free=(\d+)KB max_used=(\d+)KB', log)]
    cp_idle = [int(value) for value in re.findall(r'state=0 PSRAM free=(\d+)', log)]
    # Compare the latter half after startup caches have been exercised. AP is
    # logged in KiB; CP idle free space is logged in bytes at the stop boundary.
    ap_tail = ap[len(ap) // 2:]
    cp_tail = cp_idle[len(cp_idle) // 2:]
    quarter = len(ap) // 4
    ap_baseline_floor = min((free for free, _ in ap[quarter:2 * quarter]), default=None)
    ap_final_floor = min((free for free, _ in ap[3 * quarter:]), default=None)
    if len(ap) < 120 or len(cp_idle) < 20:
        failures.append('insufficient AP/CP heap observations')
    if ap_tail and len({used for _, used in ap_tail}) != 1:
        failures.append('AP high-water usage did not plateau in the latter half')
    if ap_baseline_floor is not None and ap_final_floor < ap_baseline_floor:
        failures.append('AP free-space floor declined after warmup')
    if cp_tail and min(cp_tail) != max(cp_tail):
        failures.append('CP idle free space did not remain constant in the latter half')
    result = dict(passed=not failures, failures=failures, elapsed_seconds=report['elapsed_seconds'],
                  switches=report['switches'], frames=report['frames'],
                  log_sha256=hashlib.sha256(raw).hexdigest(), error_lines=errors,
                  ap_heap_samples=len(ap), ap_heap_values_kib=sorted(set(ap)),
                  ap_latter_half_values_kib=sorted(set(ap_tail)),
                  ap_baseline_free_floor_kib=ap_baseline_floor, ap_final_free_floor_kib=ap_final_floor,
                  cp_idle_samples=len(cp_idle), cp_latter_half_free_bytes=sorted(set(cp_tail)),
                  qualification='Unattended stability only; this is not enrollment, liveness or accuracy acceptance.')
    (directory / 'audit.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    result = audit(args.directory)
    print(json.dumps(result, indent=2))
    if not result['passed']:
        raise SystemExit(1)
