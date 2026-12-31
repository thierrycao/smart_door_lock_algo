from pathlib import Path
import tempfile
import unittest

from tools.smart_door_lock_algo.analyze_rotation_benchmark import analyze


class RotationBenchmarkTests(unittest.TestCase):
    def test_preserves_bad_baseline_and_good_candidate(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'log'
            path.write_text(
                '[PIPE] bench case=0 profile=0 width=640 angle=270 avg_us=32880 errors=305955 guards=0 ret=0\n'
                '[PIPE] bench case=1 profile=4 width=640 angle=270 avg_us=12070 errors=0 guards=0 ret=0\n')
            result = analyze(path, 2)
            self.assertTrue(result['complete'])
            self.assertFalse(result['all_correct'])
            self.assertEqual(result['profiles_correct'], {'0': False, '4': True})

    def test_allocation_failure_or_missing_case_is_not_complete(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'log'
            path.write_text('[PIPE] bench case=0 alloc_failed=1\n')
            self.assertFalse(analyze(path, 1)['complete'])
            path.write_text('[PIPE] bench case=0 profile=4 width=320 angle=90 avg_us=3100 errors=0 guards=0 ret=0\n')
            self.assertFalse(analyze(path, 2)['complete'])
