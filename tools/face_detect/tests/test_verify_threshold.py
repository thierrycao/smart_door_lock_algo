import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from tools.face_detect import protocol as p
from tools.face_detect import verify_threshold as vt
from tools.face_detect.verify_threshold import parse_parameter_log, test_config


class LostSetResponseClient:
    height = 240

    def __init__(self):
        self.config = p.CONFIG.unpack(p.checked_config(p.DEFAULTS, self.height))
        self.set_calls = 0
        self.closed = False

    def command(self, message_id, payload=b'', **kwargs):
        if message_id == p.GET_CONFIG:
            return p.CONFIG.pack(*self.config)
        if message_id == p.STATUS:
            return struct.pack('<5I', 0, 0, 0, 0, 100)
        if message_id == p.SET_CONFIG:
            self.set_calls += 1
            self.config = p.CONFIG.unpack(payload)
            if self.set_calls == 1:
                raise TimeoutError('response lost after persistence')
            return b''
        raise AssertionError(f'unexpected command 0x{message_id:04x}')

    def close(self):
        self.closed = True


class UnrecoverableClient(LostSetResponseClient):
    def __init__(self):
        super().__init__()
        self.set_failed = False

    def command(self, message_id, payload=b'', **kwargs):
        if self.set_failed and message_id in (p.STATUS, p.SET_CONFIG):
            raise OSError('device offline during restore')
        if message_id == p.SET_CONFIG:
            self.set_calls += 1
            self.config = p.CONFIG.unpack(payload)
            self.set_failed = True
            raise TimeoutError('response lost after persistence')
        return super().command(message_id, payload, **kwargs)

class NoopCapture:
    def __init__(self, *args):
        pass

    def start(self):
        pass

    def stop(self):
        pass

class ThresholdVerificationTests(unittest.TestCase):
    def test_parameter_log_reads_both_engine_keys(self):
        log=(b'noise\r\n[CTRL] params[7] 50008 = 0.500000\r\n'
             b'[CTRL] params[8] 10001 = 0.370000\r\n'
             b'[CTRL] params[9] 10002 = 0.370000\r\n'
             b'[CTRL] params[8] 10001 = 0.250000\r\n')
        self.assertEqual(parse_parameter_log(log), {10001:.25, 10002:.37})

    def test_test_config_only_changes_threshold(self):
        original=p.CONFIG.unpack(p.checked_config(p.DEFAULTS,240))
        updated=test_config(original,.37,240)
        self.assertEqual(updated[:-1], original[:-1])
        self.assertAlmostEqual(updated[-1],.37)
        self.assertEqual(len(p.checked_config(updated)),40)


    def test_lost_set_response_still_restores_original_config(self):
        client = LostSetResponseClient()
        original = client.config
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(vt, 'DebugCapture', NoopCapture), \
                patch.object(vt, 'discover_client', return_value=('COMX', client)), \
                patch.object(vt.time, 'sleep', lambda _seconds: None):
            with self.assertRaisesRegex(TimeoutError, 'response lost'):
                vt.run(None, 'COM5', .37, Path(tmp), 1)
            report = json.loads((Path(tmp) / 'report.json').read_text(encoding='utf-8'))
        self.assertEqual(client.set_calls, 2)
        self.assertEqual(client.config, original)
        self.assertEqual(tuple(report['restored_config']), original)
        self.assertNotIn('restore_error', report)
        self.assertEqual(report['restore_state'], 'restored')
        self.assertEqual(report['result'], 'failed')
        self.assertFalse(report['manual_recovery_required'])
        self.assertTrue(client.closed)

    def test_restore_failure_marks_manual_recovery_required(self):
        client = UnrecoverableClient()
        original = client.config
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(vt, 'DebugCapture', NoopCapture), \
                patch.object(vt, 'discover_client', side_effect=[
                    ('COMX', client), TimeoutError('device still offline')
                ]), \
                patch.object(vt.time, 'sleep', lambda _seconds: None):
            with self.assertRaisesRegex(vt.ManualRecoveryRequired, 'manual recovery required'):
                vt.run(None, 'COM5', .37, Path(tmp), 1)
            report = json.loads((Path(tmp) / 'report.json').read_text(encoding='utf-8'))
        self.assertFalse(report['complete'])
        self.assertEqual(report['result'], 'manual_recovery_required')
        self.assertEqual(report['restore_state'], 'manual_required')
        self.assertTrue(report['manual_recovery_required'])
        self.assertEqual(report['manual_recovery']['debug_port'], 'COM5')
        self.assertEqual(tuple(report['manual_recovery']['original_config']), original)
        self.assertAlmostEqual(report['manual_recovery']['temporary_config'][9], .37, places=6)
        self.assertEqual(len(report['restore_errors']), 2)
        self.assertTrue(client.closed)

if __name__ == '__main__':
    unittest.main()
