from pathlib import Path
import tempfile
import unittest

from tools.smart_door_lock_algo.profile_pipeline import device_stats, summarize


class ProfileTests(unittest.TestCase):
    def test_preview_and_warmup_do_not_pollute_frame_stats(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'device.log'
            log.write_text(
                '[PIPE] usb session=1 frame=99 write_us=900000\n'
                '[PIPE] usb session=2 frame=1 write_us=100000\n'
                '[ap] I/pipeline [PIPE] ap alg=1 frame=2 total_us=3000\n'
                '\x1b[32m[PIPE] usb session=2 frame=2 write_us=4000\x1b[0m\n'
                '[PIPE] cp interrupted-log\n', encoding='utf-8')
            _, stats = device_stats(log, 1, [{'session': 2, 'frame': 1}, {'session': 2, 'frame': 2}])
            self.assertEqual(stats['usb']['write_us']['n'], 1)
            self.assertEqual(stats['usb']['write_us']['mean'], 4)
            self.assertEqual(stats['ap']['total_us']['mean'], 3)

    def test_summary_reports_distribution(self):
        stats = summarize([5, 1, 3, 2, 4])
        self.assertEqual((stats['n'], stats['mean'], stats['median'], stats['min'], stats['max']),
                         (5, 3, 3, 1, 5))

    def test_static_scene_sampling_records_diagnostics_without_registering(self):
        import contextlib
        import io
        from types import SimpleNamespace
        from unittest.mock import patch
        from PIL import Image
        import struct
        from tools.smart_door_lock_algo import protocol as p
        from tools.smart_door_lock_algo.profile_pipeline import run

        class Device:
            width, height = 32, 24
            capabilities = p.CAP_FACE_SCENE

            def __init__(self, port):
                self.port = SimpleNamespace(timeout=0)
                self.commands = []
                self.events = []
                self.frame = 0
                self.closed = False

            def command(self, mid, payload=b''):
                self.commands.append((mid, payload))
                if mid == p.GET_CONFIG:
                    return bytes(40)
                if mid == p.NEXT_FRAME:
                    self.frame += 1
                    result = bytearray(152)
                    struct.pack_into('<4I', result, 0, 1, self.frame, 1, 1)
                    # One invalid scene catches accidental zero-filled averages.
                    flags = 0 if self.frame == 2 else 1
                    scene = p.FACE_SCENE_PAYLOAD.pack(1, self.frame, flags, *([0]*10), 2000)
                    self.events.extend([p.Frame(p.FACE_SCENE, 2, 0, scene),
                                        p.Frame(p.FACE_RESULT, 2, 0, result)])
                return b''

            def poll(self):
                events, self.events = self.events, []
                return events

            def close(self):
                self.closed = True

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / 'face.bmp'
            Image.new('L', (64, 48), 100).save(image)
            device = Device('fake')
            args = SimpleNamespace(output=root / 'report', cdc_port='fake', log_port=None,
                algorithm='face', read_timeout=.05, poll_ms=1, warmup=1, frames=4,
                results_only=True, scene=True, firmware=None, image=image)
            with patch('tools.smart_door_lock_algo.profile_pipeline.Client', return_value=device), \
                    contextlib.redirect_stdout(io.StringIO()):
                report = run(args)
            self.assertTrue(report['complete'])
            self.assertTrue(device.closed)
            self.assertEqual(report['scene_counts'], dict(measured_frames=3, valid=2, invalid=1, missing=0))
            self.assertEqual(report['scene_ms']['mean'], 2)
            self.assertEqual(len(report['input_sha256']), 64)
            mids = [mid for mid, _ in device.commands]
            self.assertIn(p.SCENE_IMAGE, mids)
            self.assertNotIn(p.REGISTER_IMAGE, mids)
            self.assertNotIn(p.BIO_BEGIN, mids)
            payload = next(data for mid, data in device.commands if mid == p.SCENE_IMAGE)
            self.assertEqual(len(payload), 4 + 32*24)
            self.assertEqual(struct.unpack_from('<HH', payload), (32, 24))

    def test_log_pairing_counts_missing_and_duplicate_measurements(self):
        from tools.smart_door_lock_algo.profile_pipeline import log_pairing
        rows = [dict(session=2, frame=i) for i in (2, 3)]
        groups = dict(cp=[dict(session=2, frame=2), dict(session=9, frame=3)],
                      ap=[dict(frame=2), dict(frame=2), dict(frame=3)],
                      scene=[dict(session=2, frame=2), dict(session=2, frame=3)])
        counts = log_pairing(groups, rows, True)
        self.assertEqual(counts['cp'], dict(expected=2, matched=1, missing=1, duplicates=0))
        self.assertEqual(counts['ap'], dict(expected=2, matched=2, missing=0, duplicates=1))
        self.assertEqual(counts['scene']['matched'], 2)
