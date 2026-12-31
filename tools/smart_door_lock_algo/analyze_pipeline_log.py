"""Summarize [PIPE] biometric stage timings from a COM5 device log."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import statistics
import math

PIPE_RE = re.compile(r'\[PIPE\]\s+(?P<name>\S+)(?P<body>.*)')
FIELD_RE = re.compile(r'(?P<key>[A-Za-z0-9_]+)=(?P<value>\d+)')


def analyze(path):
    samples = defaultdict(lambda: defaultdict(list))
    malformed = []
    for line_number, line in enumerate(Path(path).read_text(encoding='utf-8', errors='replace').splitlines(), 1):
        match = PIPE_RE.search(line)
        if not match:
            continue
        values = {m.group('key'): int(m.group('value')) for m in FIELD_RE.finditer(match.group('body'))}
        if not values:
            malformed.append(dict(line=line_number, text=line))
            continue
        if match.group('name') == 'scene' and not values.get('flags', 0) & 1:
            continue
        if match.group('name') == 'rotate' and all(k in values for k in
                ('setup_us', 'cache_before_us', 'dma_us', 'cache_after_us')):
            # irq_us and wake_us split dma_us; do not add them a second time.
            values['total_us'] = sum(values[k] for k in
                ('setup_us', 'cache_before_us', 'dma_us', 'cache_after_us'))
        for key, value in values.items():
            if key.endswith('_us') or key == 'period_us':
                samples[match.group('name')][key].append(value)

    result = dict(samples={}, malformed_lines=malformed,
                  qualification='Diagnostic timing summary; samples use local CP/AP clocks and are not cross-core subtractable.')
    for name, fields in samples.items():
        result['samples'][name] = {}
        for key, values in fields.items():
            ordered = sorted(values)
            result['samples'][name][key] = dict(count=len(values), average_us=statistics.fmean(values),
                p50_us=statistics.median(ordered),
                p95_us=ordered[math.ceil(len(ordered) * .95) - 1], max_us=max(values))
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('log', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    result = analyze(args.log)
    output = json.dumps(result, ensure_ascii=False, indent=2) + '\n'
    if args.output:
        args.output.write_text(output, encoding='utf-8')
    print(output, end='')
