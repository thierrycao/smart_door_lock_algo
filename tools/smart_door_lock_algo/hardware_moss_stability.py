"""Exercise both engines for a timed soak with explicit frame and switch evidence.

Does not enroll, erase registries or flash. A passing soak does not establish
positive recognition accuracy when no subject is present.
"""
import argparse
import json
from pathlib import Path
import struct
import time

from . import protocol as p
from .hardware_business_smoke import reconnect
from .hardware_smoke import SerialLogCapture, wait_frame, wait_palm_frame


def run(port, log_port, output, seconds=1800, minimum_switches=100):
    output.mkdir(parents=True, exist_ok=True)
    report = dict(complete=False, seconds_required=seconds, switches_required=minimum_switches,
                  frames=0, switches=0, face_frames=0, palm_frames=0, sessions=[])
    capture = SerialLogCapture(log_port, output / 'device.log')
    client = None
    started = time.monotonic()

    def save():
        report['elapsed_seconds'] = time.monotonic() - started
        (output / 'report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')

    try:
        client = reconnect(port)
        capture.start()
        client.command(p.SUBSCRIBE, struct.pack('<I', 3))
        algorithm = 'face'
        while time.monotonic() - started < seconds or report['switches'] < minimum_switches:
            client.command(p.CAMERA_START)
            client.command(p.START_ALGORITHM if algorithm == 'face' else p.PALM_START)
            session_started = time.monotonic()
            frames = 0
            while time.monotonic() - session_started < 10:
                client.command(p.NEXT_FRAME)
                if algorithm == 'face':
                    wait_frame(client)
                else:
                    wait_palm_frame(client)
                frames += 1
                report['frames'] += 1
                report[algorithm + '_frames'] += 1
            client.command(p.STOP_ALGORITHM if algorithm == 'face' else p.PALM_STOP)
            report['sessions'].append(dict(algorithm=algorithm, frames=frames,
                elapsed_seconds=time.monotonic() - started))
            # A switch is counted only after the next engine has also run.
            report['switches'] = max(0, len(report['sessions']) - 1)
            save()
            print('{} sessions={} frames={} elapsed={:.1f}s'.format(algorithm,
                len(report['sessions']), report['frames'], report['elapsed_seconds']), flush=True)
            algorithm = 'palm' if algorithm == 'face' else 'face'
        client.command(p.CAMERA_STOP)
        report['complete'] = True
    except Exception as error:
        report['error'] = repr(error)
        raise
    finally:
        if client:
            client.close()
        report['log_capture'] = capture.stop()
        report['complete'] = report['complete'] and report['log_capture']['ok']
        save()
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cdc-port', required=True)
    parser.add_argument('--log-port', default='COM5')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--seconds', type=int, default=1800)
    parser.add_argument('--switches', type=int, default=100)
    args = parser.parse_args()
    if args.seconds <= 0 or args.switches < 0:
        parser.error('duration must be positive and switches nonnegative')
    result = run(args.cdc_port, args.log_port, args.output, args.seconds, args.switches)
    if not result['complete']:
        raise SystemExit(1)
