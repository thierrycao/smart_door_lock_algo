"""Validate and normalize an offline face-image corpus for CUP2 registration tests."""
import argparse
import hashlib
import json
from pathlib import Path

from PIL import Image


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--input', type=Path, required=True)
    ap.add_argument('--output', type=Path, required=True)
    ap.add_argument('--resolution', type=int, choices=(320,640), default=320)
    args = ap.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    rows = []
    errors = []
    hashes = {}
    for path in sorted(p for p in args.input.rglob('*') if p.is_file()):
        row = {'name': path.name, 'path': str(path), 'ok': False}
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            with Image.open(path) as image:
                row.update({'format': image.format, 'mode': image.mode,
                            'width': image.width, 'height': image.height,
                            'sha256': digest})
                expected=(args.resolution,args.resolution*3//4)
                if image.size != expected:
                    raise ValueError(f'expected {expected}, got {image.size}')
                gray = image.convert('L')
                normalized = args.output / 'gray' / f'{len(rows):03d}.pgm'
                normalized.parent.mkdir(parents=True, exist_ok=True)
                gray.save(normalized, format='PPM')
                row['normalized'] = str(normalized)
            if digest in hashes:
                raise ValueError(f'duplicate content of {hashes[digest]}')
            hashes[digest] = path.name
            row['ok'] = True
        except Exception as exc:
            row['error'] = str(exc)
            errors.append(row)
        rows.append(row)
    report = {'input': str(args.input), 'count': len(rows),
              'valid_count': sum(r['ok'] for r in rows),
              'error_count': len(errors), 'files': rows}
    (args.output / 'manifest.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({k: report[k] for k in ('count', 'valid_count', 'error_count')}, ensure_ascii=False))
    if errors:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
