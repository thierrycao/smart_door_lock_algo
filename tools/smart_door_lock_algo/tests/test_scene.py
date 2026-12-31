import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
from PySide6 import QtCore, QtWidgets as Q
from tools.smart_door_lock_algo import protocol as p
from tools.smart_door_lock_algo.gui import Workbench
from tools.smart_door_lock_algo.profile_pipeline import device_stats
from tools.smart_door_lock_algo.tests.test_gui import Device


def scene_event(frame=1, flags=5, elapsed=1452, session=2):
    return p.Frame(p.FACE_SCENE, 2, 0, p.FACE_SCENE_PAYLOAD.pack(
        session, frame, flags, 13000, 11500, -1500, 18000, 8000,
        10000, 2250, 18000, 0, 0, elapsed))


class SceneProtocolTests(unittest.TestCase):
    def test_metering_overlay_restores_small_window_and_scales_both(self):
        state = dict(flags=1, known_mask=255, error=0, width=640, height=480,
                     values=(90,85,150,175,20,15,40,30))
        self.assertEqual(p.metering_rectangles(state,640,480),
                         ((360,170,240,180),(400,200,160,120)))
        self.assertEqual(p.metering_rectangles(state,320,240),
                         ((180,85,120,90),(200,100,80,60)))
        # Preserve quantized odd dimensions without doubling rounded half sizes.
        state['values'] = (90,85,150,175,20,15,41,31)
        self.assertEqual(p.metering_rectangles(state,640,480)[1], (398,198,164,124))
        state['values'] = (90,85,150,175,0,0,0,0)
        self.assertEqual(p.metering_rectangles(state,640,480), ((360,170,240,180),))
        state['known_mask'] = 0
        self.assertEqual(p.metering_rectangles(state,640,480), ())

    def test_tuning_brightness_extension_and_legacy(self):
        old = tuning_event().payload
        legacy = p.parse_image_tuning(old)
        self.assertIsNone(legacy['highlights_x10000'])
        extended = p.parse_image_tuning(old + struct.pack('<2I', 1234, 5678))
        self.assertEqual(extended['highlights_x10000'], 1234)
        self.assertEqual(extended['shadows_x10000'], 5678)
        self.assertEqual(extended['level'], legacy['level'])
        for length in (1, 4, 7, 9, 12):
            with self.assertRaises(ValueError):
                p.parse_image_tuning(old + bytes(length))

    def test_wire_signed_gap_and_combined_flags(self):
        scene = p.parse_face_scene(scene_event(flags=7).payload)
        self.assertEqual(scene['background_gap_x100'], -1500)
        self.assertEqual(scene['analyze_us'], 1452)
        self.assertEqual(p.scene_label(scene), '逆光 / 侧光')
        self.assertEqual(p.scene_label(p.parse_face_scene(scene_event(flags=1).payload)), '正常')
        self.assertEqual(p.scene_label(p.parse_face_scene(scene_event(flags=0).payload)), '—')
        with self.assertRaises(ValueError):
            p.parse_face_scene(scene_event().payload[:-1])

    def test_opt_in_preserves_legacy_and_preview_only_subscriptions(self):
        for mask in (0, 1, 2, 3):
            self.assertEqual(p.face_scene_subscription(0, mask), mask)
        self.assertEqual(p.face_scene_subscription(p.CAP_FACE_SCENE, 3), 7)
        self.assertEqual(p.face_scene_subscription(p.CAP_FACE_SCENE, 2), 6)
        self.assertEqual(p.face_scene_subscription(p.CAP_FACE_SCENE, 1), 1)
        self.assertEqual(p.face_scene_subscription(p.CAP_IMAGE_TUNING, 2), 6)
        self.assertEqual(p.face_scene_subscription(p.CAP_IMAGE_TUNING, 1), 1)

    def test_invalid_and_unpaired_scene_timings_do_not_enter_distribution(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'device.log'
            log.write_text(
                '[PIPE] scene session=2 frame=1 flags=1 analyze_us=9000\n'
                '[PIPE] scene session=2 frame=2 flags=0 analyze_us=0\n'
                '[PIPE] scene session=2 frame=3 flags=5 analyze_us=2000\n'
                '[PIPE] scene session=9 frame=3 flags=1 analyze_us=999000\n')
            _, stats = device_stats(log, 1, [dict(session=2, frame=i) for i in (1,2,3)])
            self.assertEqual(stats['scene']['analyze_us']['n'], 1)
            self.assertEqual(stats['scene']['analyze_us']['mean'], 2)


class SceneGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Q.QApplication.instance() or Q.QApplication([])

    def setUp(self):
        self.enterContext(patch.object(Workbench, 'settings_application', 'SceneIntegrationTests'))
        self.settings = QtCore.QSettings('ListenAI', 'SceneIntegrationTests')
        self.settings.clear()
        self.window = Workbench()
        self.window.timer.stop()
        self.window.speech.mute(True)
        self.window.client = Device()
        self.window.client.capabilities |= p.CAP_FACE_SCENE
        self.window.state = 2
        self.window.minimum_session = 2
        self.window.enable_controls()

    def tearDown(self):
        self.window.close()
        self.app.processEvents()
        self.settings.clear()

    def show_result(self, frame):
        data = bytearray(152)
        struct.pack_into('<4I', data, 0, 2, frame, 0, 1)
        result = p.parse_result(data)
        result['algorithm'] = p.ALGO_FACE
        self.window.show_frame((2, frame, 0), bytes(320*240), result)

    def test_scene_before_result_and_late_scene_match_only_current_frame(self):
        self.window.handle_event(scene_event())
        self.show_result(1)
        self.assertEqual(self.window.result_labels['scene'].text(), '侧光')
        self.assertEqual(self.window.result_labels['scene_time'].text(), '1.452 ms')
        self.show_result(2)
        self.assertEqual(self.window.result_labels['scene_time'].text(), '1.452 ms')
        self.window.handle_event(scene_event(1, elapsed=999999))
        self.assertEqual(self.window.result_labels['scene_time'].text(), '1.452 ms')
        self.window.handle_event(scene_event(2, flags=9, elapsed=2100))
        self.assertEqual(self.window.result_labels['scene'].text(), '偏暗')
        self.assertEqual(self.window.result_labels['scene_time'].text(), '2.100 ms')
        self.window.handle_event(scene_event(2, flags=0))
        self.assertEqual(self.window.result_labels['scene'].text(), '—')

    def test_missing_diagnostic_does_not_block_credit_and_cache_is_bounded(self):
        self.window.frame_requested = True
        self.show_result(1)
        self.assertFalse(self.window.frame_requested)
        for frame in range(2, 50):
            self.window.handle_event(scene_event(frame))
        self.assertLessEqual(len(self.window.scene_frames), 8)
        self.window.clear_frames()
        self.assertFalse(self.window.scene_frames)
        self.assertEqual(self.window.result_labels['scene_time'].text(), '—')

    def test_old_firmware_and_palm_hide_scene_fields(self):
        form = self.window.result_labels['scores'].parentWidget().layout()
        self.assertTrue(form.isRowVisible(self.window.result_labels['scene']))
        self.window.client.capabilities &= ~p.CAP_FACE_SCENE
        self.window.enable_controls()
        self.assertFalse(form.isRowVisible(self.window.result_labels['scene']))
        self.window.client.capabilities |= p.CAP_FACE_SCENE
        self.window.algorithm_buttons.button(p.ALGO_PALM).setChecked(True)
        self.window.enable_controls()
        self.window.handle_event(scene_event())
        self.assertFalse(self.window.scene_frames)
        self.assertFalse(form.isRowVisible(self.window.result_labels['scene']))

    def test_static_diagnostic_keeps_credit_available_after_live_result(self):
        data = bytearray(152)
        struct.pack_into('<4I', data, 0, 2, 1, 1, 1)
        struct.pack_into('<f', data, 32, .9)
        struct.pack_into('<I', data, 88, 1)  # feature_valid
        struct.pack_into('<I', data, 96, 1)  # is_live
        result = p.parse_result(data)
        result['algorithm'] = p.ALGO_FACE
        self.window.state = 4
        self.window.frame_requested = True
        self.window.show_frame((2,1,1), bytes(320*240), result)
        self.assertFalse(self.window.frame_requested)
        self.window.enable_controls()
        self.assertIn('静态诊断', self.window.stream_info.text())
        self.window.clear_frames()
        self.assertFalse(self.window.is_static_diagnostic())


def tuning_event(frame=1, source=0, mean=24000, assessment=3, advice=3, mode=1, level=-1, session=2, state=None):
    return p.Frame(p.IMAGE_TUNING, 2, 0, p.IMAGE_TUNING_PAYLOAD.pack(
        session, frame, 1, source, assessment, advice, mean, 4000, 22000,
        170, mode, level, 0, (2 if mode == 1 else 6) if state is None else state, 1, 2, 0, 0))


class TuningGuiTests(SceneGuiTests):
    def setUp(self):
        super().setUp()
        self.window.client.capabilities |= p.CAP_IMAGE_TUNING
        self.window.enable_controls()

    def test_brightness_face_pairs_with_exact_frame_and_clears_for_no_target(self):
        self.window.handle_event(tuning_event(source=1, mean=13000))
        self.show_result(1)
        self.assertEqual(self.window.result_labels['brightness_face'].text(), '130.00')
        self.assertEqual(self.window.result_labels['brightness_background'].text(), '—')
        # Scene arriving after the result still fills the same sampled frame.
        self.window.handle_event(scene_event())
        self.assertEqual(self.window.result_labels['brightness_background'].text(), '115.00')
        self.assertEqual(self.window.result_labels['brightness_sides'].text(), '180.00 / 80.00')
        self.assertIn('0.00% / 0.00%', self.window.result_labels['brightness_ratios'].text())
        sample_text = self.window.result_labels['brightness_sample'].text()
        self.assertNotIn('最近采样', sample_text)
        self.show_result(2)
        self.assertEqual(self.window.result_labels['brightness_sample'].text(), sample_text)
        self.assertIn('帧 1 · 灰度 0～255', sample_text)
        event = tuning_event(frame=3, source=0, mean=21000)
        event = p.Frame(p.IMAGE_TUNING, 2, 0, event.payload + struct.pack('<2I', 1250, 500))
        self.window.handle_event(event)
        self.show_result(3)
        self.assertEqual(self.window.result_labels['brightness_face'].text(), '—')
        self.assertEqual(self.window.result_labels['brightness_background'].text(), '—')
        self.assertEqual(self.window.result_labels['brightness_frame'].text(), '210.00')
        self.assertIn('12.50% / 5.00%', self.window.result_labels['brightness_ratios'].text())
        self.window.clear_frames()
        self.assertEqual(self.window.result_labels['brightness_frame'].text(), '—')

    def test_brightness_invalid_is_not_zero_and_other_session_is_not_reused(self):
        event = bytearray(tuning_event(source=1).payload + struct.pack('<2I', 0, 0))
        struct.pack_into('<I', event, 8, 0)
        self.window.handle_event(p.Frame(p.IMAGE_TUNING, 2, 0, bytes(event)))
        self.show_result(1)
        self.assertEqual(self.window.result_labels['brightness_face'].text(), '—')
        self.assertEqual(self.window.result_labels['brightness_ratios'].text(), '—')
        self.window.display_scene((3, 1))
        self.assertEqual(self.window.result_labels['brightness_sample'].text(), '—')

    def test_brightness_palm_ratios_and_legacy_unknown(self):
        self.window.algorithm_buttons.button(p.ALGO_PALM).setChecked(True)
        self.window.handle_event(tuning_event(source=2, mean=12500))
        self.window.display_scene((2, 1))
        self.assertEqual(self.window.result_labels['brightness_palm'].text(), '125.00')
        self.assertEqual(self.window.result_labels['brightness_ratios'].text(), '—')
        event = tuning_event(frame=2, source=2, mean=12500)
        self.window.handle_event(p.Frame(p.IMAGE_TUNING, 2, 0,
            event.payload + struct.pack('<2I', 125, 250)))
        self.window.display_scene((2, 2))
        self.assertIn('1.25% / 2.50%（手掌关键点矩形）', self.window.result_labels['brightness_ratios'].text())

    # Dedicated tests below; legacy scene behavior is covered by SceneGuiTests.
    def test_old_firmware_and_palm_hide_scene_fields(self):
        form = self.window.result_labels['scores'].parentWidget().layout()
        self.window.algorithm_buttons.button(p.ALGO_PALM).setChecked(True)
        self.window.enable_controls()
        self.assertTrue(form.isRowVisible(self.window.result_labels['scene']))
        self.assertTrue(form.isRowVisible(self.window.result_labels['tuning_mode']))
        self.window.client.capabilities &= ~p.CAP_FACE_SCENE
        self.window.enable_controls()
        self.assertTrue(form.isRowVisible(self.window.result_labels['scene']))
        self.window.state = 4  # Static palm input never adjusts the live camera.
        self.window.enable_controls()
        self.assertFalse(form.isRowVisible(self.window.result_labels['scene']))
        self.window.state = 2
        self.window.client.capabilities &= ~p.CAP_IMAGE_TUNING
        self.window.enable_controls()
        self.assertFalse(form.isRowVisible(self.window.result_labels['scene']))

    def test_palm_target_no_target_manual_and_late_events(self):
        self.window.algorithm_buttons.button(p.ALGO_PALM).setChecked(True)
        self.window.enable_controls()
        self.window.handle_event(tuning_event(source=1))  # Wrong target kind.
        self.assertFalse(self.window.tuning_frames)
        self.window.handle_event(tuning_event(source=2, mean=13000, assessment=2, advice=2))
        data = bytearray(72)
        struct.pack_into('<3I', data, 0, 2, 1, 1)
        result = p.parse_palm_result(data)
        result['algorithm'] = p.ALGO_PALM
        self.window.frame_requested = True
        self.window.show_frame((2, 1, 0), bytes(320*240), result)
        self.assertFalse(self.window.frame_requested)
        self.assertIn('手掌', self.window.result_labels['scene'].text())
        self.assertIn('130.0', self.window.result_labels['scene'].text())
        self.assertIn('自动调参', self.window.result_labels['tuning_mode'].text())
        self.window.handle_event(tuning_event(frame=2, source=0, mode=2))
        result.update(frame=2, has_palm=0)
        self.window.show_frame((2, 2, 0), bytes(320*240), result)
        self.assertIn('无目标·全图', self.window.result_labels['scene'].text())
        self.assertIn('手动接管', self.window.result_labels['tuning_mode'].text())
        self.window.handle_event(tuning_event(frame=1, source=2))
        self.assertIn('无目标·全图', self.window.result_labels['scene'].text())
        result.update(frame=3)
        self.window.show_frame((2, 3, 0), bytes(320*240), result)
        self.assertIn('无目标·全图', self.window.result_labels['scene'].text())
        self.assertNotIn('最近采样帧', self.window.result_labels['scene'].text())
        self.window.clear_frames()
        self.assertFalse(self.window.tuning_frames)

    def test_palm_without_preview_updates_lighting(self):
        self.window.algorithm_buttons.button(p.ALGO_PALM).setChecked(True)
        self.window.headless_algorithm = True
        self.window.handle_event(tuning_event(source=2))
        data = bytearray(72)
        struct.pack_into('<3I', data, 0, 2, 1, 1)
        self.window.handle_event(p.Frame(p.PALM_RESULT, 2, 0, bytes(data)))
        self.assertIn('手掌', self.window.result_labels['scene'].text())
        self.assertEqual(self.window.result_labels['scene_time'].text(), '0.170 ms')

    def test_scene_before_result_and_late_scene_match_only_current_frame(self):
        self.window.handle_event(tuning_event())
        self.show_result(1)
        self.assertIn('无目标·全图', self.window.result_labels['scene'].text())
        self.assertIn('偏亮', self.window.result_labels['scene'].text())
        self.assertIn('建议调暗', self.window.result_labels['scene'].text())
        self.assertIn('自动调参', self.window.result_labels['tuning_mode'].text())
        self.assertIn('-1', self.window.result_labels['tuning_mode'].text())
        self.assertEqual(self.window.result_labels['scene_time'].text(), '0.170 ms')
        self.window.handle_event(tuning_event(2, source=1, mean=7000, assessment=1, advice=1, mode=2))
        self.show_result(2)
        self.assertIn('人脸', self.window.result_labels['scene'].text())
        self.assertIn('手动接管', self.window.result_labels['tuning_mode'].text())
        self.window.handle_event(tuning_event(3, source=0, mean=3000, assessment=1, advice=1, mode=2))
        self.show_result(3)
        self.assertIn('无目标·全图', self.window.result_labels['scene'].text())
        self.assertIn('30.0', self.window.result_labels['scene'].text())
        self.assertIn('光照判断继续', self.window.result_labels['tuning_mode'].text())

    def test_missing_diagnostic_does_not_block_credit_and_cache_is_bounded(self):
        self.window.frame_requested = True
        self.show_result(1)
        self.assertFalse(self.window.frame_requested)
        self.assertIn('等待', self.window.result_labels['scene'].text())
        for frame in range(2, 50):
            self.window.handle_event(tuning_event(frame))
        self.assertLessEqual(len(self.window.tuning_frames), 8)
        self.show_result(50)
        self.assertNotIn('最近采样帧', self.window.result_labels['scene'].text())
        self.assertIn('帧 49', self.window.result_labels['brightness_sample'].text())
        self.window.clear_frames()
        self.assertFalse(self.window.tuning_frames)
        self.assertEqual(self.window.result_labels['tuning_mode'].text(), '—')

    def test_modes_and_signed_level(self):
        decoded = p.parse_image_tuning(tuning_event(level=-2).payload)
        self.assertEqual(decoded['level'], -2)
        self.assertIn('仅判断', p.tuning_mode_label(p.parse_image_tuning(tuning_event(mode=0).payload)))
        self.assertIn('故障', p.tuning_mode_label(p.parse_image_tuning(tuning_event(mode=3).payload)))
        self.assertIn('已达边界', p.tuning_mode_label(p.parse_image_tuning(tuning_event(mode=1, state=4).payload)))
        self.assertNotIn('已达边界', p.tuning_mode_label(p.parse_image_tuning(tuning_event(mode=1, state=2).payload)))
        decoded['valid'] = 0
        self.assertIn('无法判断', p.tuning_label(decoded))
        with self.assertRaises(ValueError):
            p.parse_image_tuning(b'')
        self.window.handle_event(tuning_event(1))
        self.show_result(1)
        self.window.handle_event(tuning_event(2, mode=0))
        self.show_result(2)
        self.assertIn('不写寄存器', self.window.result_labels['tuning_mode'].text())
        self.window.handle_event(tuning_event(1, session=1, mode=1))
        self.assertIn('不写寄存器', self.window.result_labels['tuning_mode'].text())
