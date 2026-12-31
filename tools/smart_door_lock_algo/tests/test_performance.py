import unittest

from tools.smart_door_lock_algo.performance import (
    PipelineTimingStore, host_frame_timing, parse_pipeline_line)


class PipelineLogTests(unittest.TestCase):
    def test_host_frame_timing_records_request_event_and_render_intervals(self):
        timing = host_frame_timing(10.0, 10.2, 10.27, 10.25)
        self.assertAlmostEqual(timing['request_to_ready_ms'], 270.0)
        self.assertAlmostEqual(timing['first_event_to_ready_ms'], 70.0)
        self.assertAlmostEqual(timing['gui_ms'], 20.0)
        self.assertEqual(timing['request_kind'], 'next_frame')

    def test_self_paced_frame_has_no_fake_host_request_duration(self):
        timing = host_frame_timing(None, 20.0, 20.02, 20.01)
        self.assertNotIn('request_to_ready_ms', timing)
        self.assertAlmostEqual(timing['first_event_to_ready_ms'], 20.0)
        self.assertEqual(timing['request_kind'], 'self_paced_or_unsolicited')
    def test_parses_named_pipeline_records_with_signed_and_string_fields(self):
        parsed = parse_pipeline_line(
            '\x1b[32m[ap] I/pipeline [PIPE] tuning session=7 frame=11 face=1 '
            'level=-2 advice=1 analyze_us=2000 decision_us=30 apply_us=80 '
            'settle_ms=125 source=2 ret=-5\x1b[0m')
        self.assertEqual(parsed['stage'], 'tuning')
        self.assertEqual(parsed['session'], 7)
        self.assertEqual(parsed['frame'], 11)
        self.assertEqual(parsed['level'], -2)
        self.assertEqual(parsed['source'], 2)
        self.assertEqual(parsed['ret'], -5)

    def test_joins_cp_ap_usb_and_tuning_by_session_frame(self):
        store = PipelineTimingStore()
        lines = [
            '[PIPE] bio_begin session=7 request=42 alg=1 action=2 at_us=100',
            '[PIPE] ap alg=1 frame=11 prep_us=50 algorithm_us=300 notify_us=20 total_us=370 targets=1',
            '[PIPE] cp session=7 frame=11 alg=1 cmd_queue_us=20 capture_us=100 submit_us=500 roundtrip_us=450 dispatch_us=30 total_us=600 request_at=100 result_at=700',
            '[PIPE] usb session=7 frame=11 queue_us=12 write_us=200 bytes=153600 start_at=701 end_at=901',
            '[PIPE] tuning session=7 frame=11 face=1 mean=12000 level=0 advice=2 direction=0 state=0 switched=0 analyze_us=2000 decision_us=30 apply_us=0 settle_ms=0 failures=0 source=1',
            '[PIPE] bio_frame session=7 request=42 frame=11 ordinal=1 has_face=1 live=1 feature=1 usable=1 matched=0 target=1 confirms=1 outcome=1 elapsed_us=90000 at_us=90100',
            '[PIPE] bio_end session=7 request=42 outcome=3 frame=11 elapsed_us=90000 error=0 at_us=90100',
        ]
        for line in lines:
            store.ingest(line, received_at=1.0)
        row = store.frame_rows()[-1]
        self.assertEqual((row['session'], row['frame']), (7, 11))
        self.assertEqual(row['cp']['roundtrip_us'], 450)
        self.assertEqual(row['ap']['algorithm_us'], 300)
        self.assertEqual(row['usb']['write_us'], 200)
        self.assertEqual(row['tuning']['analyze_us'], 2000)
        session = store.business_rows()[-1]
        self.assertEqual(session['end']['elapsed_us'], 90000)

    def test_supports_positional_dual_terminal_and_bounded_history(self):
        parsed = parse_pipeline_line('[PIPE] bio_end 9 22 3 4 0')
        self.assertEqual(parsed['face_outcome'], 3)
        self.assertEqual(parsed['palm_outcome'], 4)
        store = PipelineTimingStore(max_frames=2)
        store.ingest('[PIPE] bio_begin session=9 request=22 alg=1+2 action=recognize at_us=1')
        store.ingest('[PIPE] ap alg=1 frame=1 prep_us=1 algorithm_us=2 notify_us=3 total_us=6 targets=0')
        store.ingest('[PIPE] ap alg=1 frame=2 prep_us=1 algorithm_us=2 notify_us=3 total_us=6 targets=0')
        store.ingest('[PIPE] ap alg=1 frame=3 prep_us=1 algorithm_us=2 notify_us=3 total_us=6 targets=0')
        store.ingest('[PIPE] bio_end 9 22 3 4 0')
        self.assertEqual(len(store.frame_rows()), 2)
        self.assertEqual(store.business_rows()[-1]['end']['face_outcome'], 3)

    def test_ignores_malformed_and_non_pipeline_lines(self):
        self.assertIsNone(parse_pipeline_line('ordinary log output'))
        self.assertIsNone(parse_pipeline_line('[PIPE] malformed'))
        self.assertIsNone(parse_pipeline_line('[PIPE] ap not-a-field'))
