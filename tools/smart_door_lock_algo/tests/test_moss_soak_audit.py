import json
from pathlib import Path
import tempfile
import unittest

from tools.smart_door_lock_algo.audit_moss_soak import audit


class SoakAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.report = dict(complete=True, log_capture=dict(ok=True), elapsed_seconds=1801,
                           switches=100, face_frames=51, palm_frames=50, frames=101,
                           sessions=[dict(algorithm='face' if i % 2 == 0 else 'palm', frames=1)
                                     for i in range(101)])
        self.lines = ['AP PSRAM heap: free=2200KB max_used=1600KB\n'
                      'state=0 PSRAM free=1500000 largest=1400000 minimum=1000000\n'] * 180

    def run_audit(self):
        (self.directory / 'report.json').write_text(json.dumps(self.report), encoding='utf-8')
        (self.directory / 'device.log').write_text(''.join(self.lines), encoding='utf-8')
        return audit(self.directory)

    def test_completed_stable_run(self):
        self.assertTrue(self.run_audit()['passed'])

    def test_interrupted_or_short_run_is_not_accepted(self):
        for field, value in [('complete', False), ('elapsed_seconds', 1799), ('switches', 99), ('frames', 102)]:
            old = self.report[field]
            self.report[field] = value
            with self.subTest(field=field):
                self.assertFalse(self.run_audit()['passed'])
            self.report[field] = old

    def test_runtime_error_not_hidden_by_successful_host_report(self):
        self.lines.append('[ap] E/fd LSFaceDoorTrack failed\n')
        result = self.run_audit()
        self.assertFalse(result['passed'])
        self.assertEqual(len(result['error_lines']), 1)

    def test_heap_loss_not_hidden_by_successful_frames(self):
        original = self.lines[:]
        for replacement in [
            'AP PSRAM heap: free=2199KB max_used=1601KB\n',
            'AP PSRAM heap: free=2199KB max_used=1600KB\n',
            'state=0 PSRAM free=1499900 largest=1400000 minimum=1000000\n',
        ]:
            self.lines = original + [replacement]
            with self.subTest(replacement=replacement):
                self.assertFalse(self.run_audit()['passed'])

    def test_missing_heap_log_is_not_evidence(self):
        self.lines = ['no heap metrics\n']
        self.assertFalse(self.run_audit()['passed'])


if __name__ == '__main__':
    unittest.main()
