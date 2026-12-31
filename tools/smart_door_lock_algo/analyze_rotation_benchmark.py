"""Validate the complete guarded on-device rotation matrix and summarize timing."""
import argparse
import json
from pathlib import Path
import re
import statistics


def analyze(path, expected_cases=36):
    text = re.sub(r'\x1b\[[0-9;]*m', '', path.read_text(encoding='utf-8', errors='replace'))
    rotations, cases = [], []
    for stage, fields in re.findall(r'\[PIPE\] (rotate|bench) ([^\r\n]*)', text):
        row = {k: int(v) for k, v in re.findall(r'(\w+)=(-?\d+)', fields)}
        if stage == 'rotate':
            rotations.append(row)
        else:
            for key in ('irq_us', 'wake_us', 'dma_us'):
                if len(rotations) >= 3 and all(key in x for x in rotations[-3:]):
                    row[key] = statistics.mean(x[key] for x in rotations[-3:])
            cases.append(row)
    required = ('profile', 'width', 'angle', 'avg_us', 'errors', 'guards', 'ret')
    complete = (len(cases) == expected_cases and {x.get('case') for x in cases} == set(range(expected_cases))
                and all(all(k in x for k in required) for x in cases))
    correct = complete and all(x.get('errors') == x.get('guards') == x.get('ret') == 0 for x in cases)
    profiles = {str(k): all(x.get('errors') == x.get('guards') == x.get('ret') == 0 for x in cases if x.get('profile') == k)
                for k in {x['profile'] for x in cases if 'profile' in x}}
    return dict(complete=complete, all_correct=correct, profiles_correct=profiles, cases=cases)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('log', type=Path)
    parser.add_argument('--expected-cases', type=int, default=36)
    parser.add_argument('--require-profile', type=int)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = analyze(args.log, args.expected_cases)
    args.output.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print('complete:', report['complete'], 'all_correct:', report['all_correct'])
    for row in report['cases']:
        print(row)
    accepted = report['complete'] and (args.require_profile is None or
                    report['profiles_correct'].get(str(args.require_profile), False))
    raise SystemExit(0 if accepted else 1)
