import json
from pathlib import Path
import tempfile
import unittest

from tools.smart_door_lock_algo.analyze_pipeline_log import analyze


class PipelineLogTests(unittest.TestCase):
    def test_summarizes_cp_ap_and_rotation_stages(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'device.log'
            path.write_text('\n'.join([
                '[PIPE] cp session=1 frame=1 alg=1 capture_us=100 submit_us=20 roundtrip_us=500 dispatch_us=30 total_us=700',
                '[PIPE] ap alg=1 frame=1 prep_us=10 algorithm_us=300 notify_us=20 total_us=330 targets=1',
                '[PIPE] rotate setup_us=2 cache_before_us=3 dma_us=8 cache_after_us=4 irq_us=7 wake_us=1',
                '[PIPE] cp session=1 frame=2 alg=1 capture_us=120 submit_us=22 roundtrip_us=550 dispatch_us=31 total_us=750',
            ]), encoding='utf-8')
            result = analyze(path)
            self.assertEqual(result['samples']['cp']['total_us']['count'], 2)
            self.assertEqual(result['samples']['cp']['total_us']['p50_us'], 725)
            self.assertEqual(result['samples']['ap']['algorithm_us']['average_us'], 300.0)
            self.assertEqual(result['samples']['rotate']['dma_us']['max_us'], 8)
            self.assertEqual(result['samples']['rotate']['total_us']['average_us'], 17)
            self.assertEqual(result['samples']['rotate']['total_us']['p95_us'], 17)

    def test_ignores_non_pipeline_lines_and_records_malformed_pipeline(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'device.log'
            path.write_text('normal line\n[PIPE] broken\n', encoding='utf-8')
            result = analyze(path)
            self.assertEqual(len(result['malformed_lines']), 1)
            self.assertEqual(result['samples'], {})

    def test_scene_summary_excludes_frames_without_valid_statistics(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'device.log'
            path.write_text('[PIPE] scene flags=0 analyze_us=0\n'
                            '[PIPE] scene flags=5 analyze_us=1800\n', encoding='utf-8')
            stats = analyze(path)['samples']['scene']['analyze_us']
            self.assertEqual(stats['count'], 1)
            self.assertEqual(stats['average_us'], 1800)


if __name__ == '__main__':
    unittest.main()
