import tempfile
import unittest
from pathlib import Path

from tools.smart_door_lock_algo.analyze_recognition_sessions import analyze


class RecognitionSessionTests(unittest.TestCase):
    def test_excludes_registration_palm_and_missing_begin(self):
        rows = []
        # Only the first entry is a face recognition session.
        for session, fields, elapsed, outcome in (
            (1, 'alg=1 action=2', 100000, 3),
            (2, 'alg=1 action=1', 300000, 6),
            (3, 'alg=1 action=3', 400000, 6),
            (4, 'alg=2 action=2', 500000, 3),
            (5, None, 600000, 3),
            (6, 'alg=1', 700000, 3),
        ):
            if fields is not None:
                rows.append(f'[PIPE] bio_begin session={session} request={session} {fields} at_us=0')
            rows.append(f'[PIPE] bio_frame session={session} request={session} frame=1 ordinal=1 '
                        f'usable=1 matched=1 elapsed_us={elapsed}')
            rows.append(f'[PIPE] bio_end session={session} request={session} outcome={outcome} '
                        f'frame=1 elapsed_us={elapsed} error=0')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'mixed.log'
            path.write_text('\n'.join(rows), encoding='utf-8')
            result = analyze(path)
            self.assertEqual(result['session_count'], 1)
            self.assertEqual(result['success_rate'], 1.0)
            self.assertEqual(result['success_by_frame']['1'], 1.0)
            self.assertEqual(result['frame_stats']['1']['interval_ms']['mean'], 100.0)
            self.assertEqual(result['success_latency_ms']['mean'], 100.0)
            # Truncated logs without a usable begin must not guess a session type.
            path.write_text('\n'.join(rows[3:]), encoding='utf-8')
            result = analyze(path)
            self.assertEqual(result['session_count'], 0)
            self.assertEqual(result['frame_stats'], {})

    def test_reconstructs_first_frames_and_success_distribution(self):
        lines = [
            '[PIPE] bio_begin session=7 request=42 alg=1 action=2 at_us=1000',
            '[PIPE] bio_frame session=7 request=42 frame=11 ordinal=1 has_face=1 live=1 feature=1 usable=1 matched=1 target=1 confirms=1 outcome=1 elapsed_us=80000 at_us=81000',
            '[PIPE] bio_frame session=7 request=42 frame=12 ordinal=2 has_face=1 live=1 feature=1 usable=1 matched=1 target=1 confirms=2 outcome=1 elapsed_us=145000 at_us=146000',
            '[PIPE] bio_end session=7 request=42 outcome=3 frame=12 elapsed_us=145500 error=0 at_us=146500',
            '[PIPE] bio_begin session=8 request=43 alg=1 action=2 at_us=2000',
            '[PIPE] bio_frame session=8 request=43 frame=1 ordinal=1 has_face=1 live=0 feature=0 usable=0 matched=0 target=1 confirms=0 outcome=1 elapsed_us=90000 at_us=92000',
            '[PIPE] bio_end session=8 request=43 outcome=4 frame=1 elapsed_us=90000 error=0 at_us=93000',
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'device.log'
            path.write_text('\n'.join(lines), encoding='utf-8')
            result = analyze(path)
        self.assertEqual(result['session_count'], 2)
        self.assertEqual(result['success_count'], 1)
        self.assertEqual(result['success_frame']['p50'], 2)
        self.assertAlmostEqual(result['success_latency_ms']['p50'], 145.5)
        self.assertAlmostEqual(result['frame_stats']['2']['interval_ms']['p50'], 65.0)
        self.assertAlmostEqual(result['success_by_frame']['1'], 0.0)
        self.assertAlmostEqual(result['success_by_frame']['2'], 0.5)

    def test_limits_sequence_to_first_ten_frames(self):
        rows = ['[PIPE] bio_begin session=1 request=1 alg=1 action=2 at_us=0']
        for index in range(1, 13):
            rows.append(f'[PIPE] bio_frame session=1 request=1 frame={index} ordinal={index} has_face=1 live=1 feature=1 usable=1 matched=0 target=1 confirms=0 outcome=1 elapsed_us={index * 1000} at_us={index * 1000}')
        rows.append('[PIPE] bio_end session=1 request=1 outcome=4 frame=12 elapsed_us=12000 error=0 at_us=12000')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'device.log'
            path.write_text('\n'.join(rows), encoding='utf-8')
            result = analyze(path)
        self.assertEqual(len(result['sessions'][0]['frames']), 10)
        self.assertEqual(sorted(result['frame_stats'], key=int), [str(i) for i in range(1, 11)])


if __name__ == '__main__':
    unittest.main()
