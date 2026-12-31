"""Behavior tests for the shared-layout, device-driven door-lock GUI."""
import json
import os
from pathlib import Path
import struct
import tempfile
import time
import threading
import unittest
from unittest.mock import patch
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6 import QtCore, QtWidgets as Q
from tools.smart_door_lock_algo.gui import Workbench
from tools.smart_door_lock_algo import protocol as p
from tools.face_detect import protocol as face


class Device:
    capabilities = p.CAP_DEVICE_WORKFLOW | p.CAP_PALM | p.CAP_SEPARATE_CAMERA
    width, height = 320, 240
    error = None
    def __init__(self):
        self.commands = []
        self.events = []
        self.state = 0
        self.camera = False
        self.session = 1
        self.request = 0
        self.action = 0
        self.algorithm = 1
        self.tuning_enabled = True
        self.measure_window_enabled = False
        self.light_percent = 0
        self.closed = False
        self.registers = {0xf0: 0x9d, 0xd5: 0x00, 0xd3: 0x40, 0x95: 0x35}

    def event(self, outcome, frame=0, status=0):
        return p.Frame(p.BIO_WORKFLOW, 2, self.request, struct.pack('<15I', self.session,
            self.request, frame, self.algorithm, self.action, outcome, 0, frame, frame, 1,
            2 if outcome == 3 else 0, 0, 0, status, 0))

    def command(self, mid, data=b'', **kwargs):
        self.commands.append((mid, data))
        if mid == p.BIO_BEGIN:
            self.algorithm, self.action = struct.unpack_from('<2I', data)
            self.session += 1
            self.request += 100
            self.state = 4 if self.action == 3 else 2
            self.camera = self.action != 3
            self.events.append(self.event(1))
        elif mid == p.CMD_BIO_BEGIN_BOTH:
            assert len(data) == 120
            self.algorithm, self.action = struct.unpack_from('<2I', data)
            self.session += 1
            self.request += 100
            self.state = 2
            self.camera = True
            self.events.append(self.event(1))
        elif mid == p.BIO_CANCEL:
            self.state = 0
            self.events.append(self.event(5))
        elif mid == p.CAMERA_START:
            self.camera = True
        elif mid == p.CAMERA_STOP:
            self.camera = False
        elif mid in (p.STOP_ALGORITHM, p.PALM_STOP):
            self.state = 0
        elif mid in (p.START_ALGORITHM, p.PALM_START):
            self.state = 2
        elif mid == face.IR:
            self.light_percent = struct.unpack('<I', data)[0]
        elif mid == p.STATUS:
            return struct.pack('<5I', self.state, self.session, 1, 0, self.light_percent)
        elif mid == p.SET_ROTATION:
            self.rotation = p.decode_rotation(data)
            return p.encode_rotation(self.rotation)
        elif mid == p.GET_ROTATION:
            if getattr(self, 'rotation_error', None):
                raise self.rotation_error
            return p.encode_rotation(getattr(self, 'rotation', 0))
        elif mid == p.GET_IMAGE_TUNING:
            return p.encode_image_tuning_enabled(self.tuning_enabled)
        elif mid == p.SET_IMAGE_TUNING:
            self.tuning_enabled = p.decode_image_tuning_enabled(data)
            return b''
        elif mid == p.GET_MEASURE_WINDOW:
            return p.encode_measure_window_enabled(self.measure_window_enabled)
        elif mid == p.SET_MEASURE_WINDOW:
            self.measure_window_enabled = p.decode_measure_window_enabled(data)
            return b''
        elif mid == p.CAMERA_STATUS:
            return struct.pack('<I', self.camera)
        elif mid == p.BIO_REGISTRY:
            return struct.pack('<2I', 1, 0)
        elif mid == p.GET_CONFIG:
            return face.CONFIG.pack(*face.DEFAULTS)
        elif mid == p.GET_PALM_CONFIG:
            return struct.pack('<f', .8)
        elif mid == p.BIO_STORAGE:
            return struct.pack('<I', 0)
        elif mid == p.GET_CAMERA_REG_CAPS:
            data = struct.pack('<6I', 1, 0, 0x21, 0xfe, 3, 3)
            for item in ((p.CAMERA_BRIGHTNESS, 0, 0xd5, 1),
                         (p.CAMERA_CONTRAST, 0, 0xd3, 1),
                         (p.CAMERA_SHARPNESS, 0, 0x95, 3)):
                data += struct.pack('<6I', item[0], item[1], item[2], item[3], 0, 0xff)
            return data
        elif mid in (p.CAMERA_REG_READ, p.CAMERA_REG_WRITE):
            format_id, timing, address, page, register, value = struct.unpack('<6I', data)
            assert (format_id, timing, address, page) == (0, 0, 0x21, 0)
            if mid == p.CAMERA_REG_WRITE:
                self.registers[register] = value
            return struct.pack('<6I', format_id, timing, address, page, register,
                               self.registers.get(register, 0))
        return b''

    def poll(self):
        events, self.events = self.events, []
        return events

    def set_activity_callback(self, callback):
        self.activity_callback = callback

    def close(self):
        self.closed = True


class WorkbenchTests(unittest.TestCase):

    def test_tuning_duration_starts_on_valid_advice_and_finishes_on_keep(self):
        darken = {'valid': 1, 'advice': 3, 'switches': 0}
        keep = {'valid': 1, 'advice': 2, 'switches': 1}
        invalid = {'valid': 0, 'advice': 3, 'switches': 2}
        self.window._observe_tuning_timing(darken, 10.0)
        self.assertIn('调节中', self.window.result_labels['tuning_elapsed'].text())
        self.window._observe_tuning_timing(invalid, 10.5)
        self.assertIn('调节中', self.window.result_labels['tuning_elapsed'].text())
        self.window._observe_tuning_timing(keep, 11.25)
        text = self.window.result_labels['tuning_elapsed'].text()
        self.assertIn('1.25 秒', text)
        self.assertIn('切 1 次', text)
        self.assertNotIn('调节中', text)

        self.connect_device()
        self.window.light.setValue(0)
        self.device.commands.clear()
        with patch.object(self.window, 'submit', side_effect=lambda work, done: done(work())), \
                patch.object(Q.QMessageBox, 'question', return_value=Q.QMessageBox.Yes) as confirm:
            self.window.start_algorithm_headless()
            self.window.tick()
        confirm.assert_called_once()
        self.assertIn((face.IR, struct.pack('<I', 100)), self.device.commands)
        self.assertIn((p.START_ALGORITHM, b''), self.device.commands)
        self.assertLess(self.device.commands.index((face.IR, struct.pack('<I', 100))),
                        self.device.commands.index((p.START_ALGORITHM, b'')))
    def test_dual_algorithm_start_button_routes_to_business_workflow(self):
        self.device.capabilities |= p.CAP_BIO_BOTH | p.CAP_LIGHT
        self.connect_device()
        blocker = QtCore.QSignalBlocker(self.window.algorithm_buttons)
        self.window.algorithm_buttons.button(p.ALGO_BOTH).setChecked(True)
        del blocker
        self.window.light.setValue(0)
        self.device.commands.clear()
        with patch.object(self.window, 'submit', side_effect=lambda work, done: done(work())):
            self.window.start_algorithm_headless()
        self.assertIsNotNone(self.window.workflow)
        self.assertTrue(any(mid == p.CMD_BIO_BEGIN_BOTH for mid, _ in self.device.commands))

    def test_face_and_palm_mean_rows_use_emphasized_font(self):
        self.connect_device()
        for field in ('brightness_face', 'brightness_palm'):
            value = self.window.result_labels[field]
            label = self.window.result_labels['scores'].parentWidget().layout().labelForField(value)
            self.assertIsNotNone(label)
            self.assertTrue(value.font().bold())
            self.assertTrue(label.font().bold())
            self.assertGreater(value.font().pointSize(), self.window.result_labels['brightness_background'].font().pointSize())
            self.assertGreater(label.font().pointSize(), self.window.result_labels['brightness_background'].font().pointSize())

    def test_workflow_start_confirms_and_sets_palm_ir_and_cancel_blocks_start(self):
        self.device.capabilities |= p.CAP_LIGHT
        self.connect_device()
        blocker = QtCore.QSignalBlocker(self.window.algorithm_buttons)
        self.window.algorithm_buttons.button(p.ALGO_PALM).setChecked(True)
        del blocker
        self.device.commands.clear()
        with patch.object(Q.QMessageBox, 'question', return_value=Q.QMessageBox.No) as confirm:
            self.window.begin_workflow('recognize')
        confirm.assert_called_once()
        self.assertFalse(any(mid in (face.IR, p.BIO_BEGIN) for mid, _ in self.device.commands))
        with patch.object(self.window, 'submit', side_effect=lambda work, done: done(work())), \
                patch.object(Q.QMessageBox, 'question', return_value=Q.QMessageBox.Yes):
            self.window.begin_workflow('recognize')
        self.assertIn((face.IR, struct.pack('<I', 100)), self.device.commands)
        self.assertTrue(any(mid == p.BIO_BEGIN for mid, _ in self.device.commands))
        self.device.commands.clear()
        self.window.workflow = None
        self.window.light.setValue(100)
        with patch.object(self.window, 'submit', side_effect=lambda work, done: done(work())), \
                patch.object(Q.QMessageBox, 'question') as confirm:
            self.window.begin_workflow('register', target_algorithm=p.ALGO_PALM)
        confirm.assert_not_called()
        self.assertFalse(any(mid == face.IR for mid, _ in self.device.commands))
        self.assertTrue(any(mid == p.BIO_BEGIN for mid, _ in self.device.commands))

    def test_palm_register_relaxes_frame_budget_only_for_palm_register(self):
        self.connect_device()
        self.window.light.setValue(100)
        self.window.policy_fields[0].setValue(60)
        cases = (
            ('register', p.ALGO_PALM, 60, 240),
            ('register', p.ALGO_PALM, 300, 300),
            ('recognize', p.ALGO_PALM, 60, 60),
            ('register', p.ALGO_FACE, 60, 60),
        )
        for mode, algo, configured, expected in cases:
            with self.subTest(mode=mode, algo=algo, configured=configured):
                self.device.commands.clear()
                self.window.workflow = None
                self.window.policy_fields[0].setValue(configured)
                with patch.object(self.window, 'submit', side_effect=lambda work, done: done(work())), \
                        patch.object(Q.QMessageBox, 'question', return_value=Q.QMessageBox.Yes):
                    self.window.begin_workflow(mode, target_algorithm=algo)
                payload = next(data for mid, data in self.device.commands if mid == p.BIO_BEGIN)
                max_frames = struct.unpack_from('<I', payload, 8)[0]
                self.assertEqual(max_frames, expected)

    def test_unified_preview_object_label_tracks_frame_algorithm(self):
        self.device.capabilities |= p.CAP_BIO_BOTH | p.CAP_BIO_FACE_FIRST_PALM
        self.connect_device()
        self.assertEqual(self.window.preview.object_label, '人脸')
        gray = bytes(self.window.width * self.window.height)
        palm = dict(algorithm=2, has_palm=1, x=10, y=20, w=60, h=80,
                    score=0.91, feature_count=128, compare_count=0)
        self.window.show_frame((1, 1, 0), gray, palm)
        self.assertEqual(self.window.preview.object_label, '掌静脉')
        face_result = dict(algorithm=1, session=1, frame=2, static=0, has_face=1,
                           x=12, y=18, w=50, h=60, face_score=0.88, pitch=0.0,
                           yaw=0.0, roll=0.0, live_status=1, real=0.9, fake=0.1,
                           id=0, score=0.0, matched=0, passed=0, attempt=0,
                           track_id=1, target_active=1, is_live=1, feature_valid=0,
                           feature_dim=0, det_lost_cnt=0, face_too_small=0,
                           confidence_filtered=0, head_pose_filtered=0,
                           eyes_filtered=0, live_filterd=0, paper_attack=0)
        self.window.show_frame((1, 2, 0), gray, face_result)
        self.assertEqual(self.window.preview.object_label, '人脸')

    def test_algorithm_start_skips_ir_prompt_when_already_at_target(self):
        self.device.capabilities |= p.CAP_LIGHT
        self.device.light_percent = 100
        self.connect_device()
        self.device.commands.clear()
        with patch.object(self.window, 'submit', side_effect=lambda work, done: done(work())), \
                patch.object(Q.QMessageBox, 'question') as confirm:
            self.window.start_algorithm_headless()
            self.window.tick()
        confirm.assert_not_called()
        self.assertFalse(any(mid == face.IR for mid, _ in self.device.commands))
        self.assertIn((p.START_ALGORITHM, b''), self.device.commands)

    def test_face_only_connection_hides_palm_and_keeps_face_registry(self):
        for orphan_details in (0, p.CAP_PALM_DETAILS):
            with self.subTest(orphan_details=orphan_details):
                self.device.capabilities = p.CAP_DEVICE_WORKFLOW | orphan_details
                self.device.face_algorithm_version = 'face.test.moss'
                self.device.palm_algorithm_version = ''
                self.device.commands.clear()
                self.connect_device()
                self.assertEqual(self.window.algorithm, p.ALGO_FACE)
                button = self.window.algorithm_buttons.button(p.ALGO_PALM)
                self.assertTrue(button.isHidden())
                self.assertFalse(button.isEnabled())
                self.assertTrue(self.window.palm_params.isHidden())
                self.assertFalse(self.window.palm_params.isEnabled())
                self.assertTrue(self.window.business_params[p.ALGO_PALM].group.isHidden())
                label = self.window.algorithm_version_labels['palm']
                self.assertTrue(label.isHidden())
                self.assertEqual(label.text(), '不支持')
                self.assertEqual(self.window.algorithm_version_labels['face'].text(), 'face.test.moss')
                self.assertEqual(self.window.registry.item(0).text(), 'ID 0')
                self.window.registry.setCurrentRow(0)
                self.window.delete_selected_face()
                self.settle()
                self.assertIn((p.BIO_DELETE, struct.pack('<2I', p.ALGO_FACE, 0)), self.device.commands)
                self.assertIn((p.BIO_REGISTRY, struct.pack('<I', p.ALGO_FACE)), self.device.commands)
                self.assertFalse(any(p.requires_palm(mid, data) for mid, data in self.device.commands))

    def test_face_only_stale_palm_selection_cannot_start_or_register(self):
        self.device.capabilities = p.CAP_DEVICE_WORKFLOW | p.CAP_ALGORITHM_ROTATION
        self.connect_device()
        blocker = QtCore.QSignalBlocker(self.window.algorithm_buttons)
        self.window.algorithm_buttons.button(p.ALGO_PALM).setChecked(True)
        del blocker
        self.device.commands.clear()
        with patch.object(Q.QFileDialog, 'getOpenFileName') as choose_image, \
                patch.object(Q.QMessageBox, 'question') as confirm:
            self.window.start_algorithm_headless()
            self.window.begin_workflow('recognize')
            self.window.begin_workflow('register')
            self.window.begin_workflow('register', image=bytes(320 * 240), image_orientation=0)
            self.window.register_image()
            self.window.clear_registry()
            self.window.stop_algorithm()
            for mid in (face.START, face.REGISTRY, face.DELETE, p.PALM_START, p.PALM_STOP,
                        p.GET_PALM_CONFIG, p.SET_PALM_CONFIG, p.GET_PALM_AREA, p.SET_PALM_AREA,
                        p.PALM_DETAILS, p.PALM_REGISTRY_DETAILS, p.REGISTER_IMAGE):
                self.window.command(mid)
            for mid in (p.BIO_BEGIN, p.BIO_REGISTRY, p.BIO_DELETE):
                self.window.command(mid, struct.pack('<I', p.ALGO_PALM))
            choose_image.assert_not_called()
            confirm.assert_not_called()
        self.assertEqual(self.device.commands, [])
        self.assertIsNone(self.window.workflow)
        self.assertIsNone(self.window.recorder)
        self.assertIn('不支持掌静脉', self.window.log.toPlainText())

    def test_palm_selection_resets_on_reconnect_capability_change_and_disconnect(self):
        self.connect_device()
        palm = self.window.algorithm_buttons.button(p.ALGO_PALM)
        palm.setChecked(True)
        self.settle()
        self.assertEqual(self.window.algorithm, p.ALGO_PALM)
        self.connect_device()
        self.assertEqual(self.window.algorithm, p.ALGO_FACE)
        palm.setChecked(True)
        self.settle()
        self.device.commands.clear()
        self.device.capabilities &= ~p.CAP_PALM
        self.window.enable_controls()
        self.assertEqual(self.window.algorithm, p.ALGO_FACE)
        self.assertTrue(palm.isHidden())
        self.assertEqual(self.device.commands, [])
        self.device.capabilities |= p.CAP_PALM
        self.window.enable_controls()
        self.assertEqual(self.window.algorithm, p.ALGO_FACE)
        self.assertFalse(palm.isHidden())
        palm.setChecked(True)
        self.settle()
        self.window.disconnect()
        self.assertEqual(self.window.algorithm, p.ALGO_BOTH)
        self.assertTrue(self.window.mode.isHidden())
        self.assertTrue(palm.isHidden())

    def test_explicit_palm_selection_uses_current_capabilities(self):
        self.device.capabilities |= p.CAP_FACE_SCENE
        self.connect_device()
        self.device.capabilities &= ~p.CAP_FACE_SCENE
        self.window.enable_controls()
        self.assertEqual(self.window.algorithm, p.ALGO_FACE)
        self.device.capabilities |= p.CAP_FACE_SCENE
        self.window.algorithm_buttons.button(p.ALGO_PALM).setChecked(True)
        self.settle()
        self.window.enable_controls()
        self.assertEqual(self.window.algorithm, p.ALGO_PALM)
        self.assertIn((p.BIO_REGISTRY, struct.pack('<I', p.ALGO_PALM)), self.device.commands)
        self.assertFalse(self.window.palm_params.isHidden())

    def test_legacy_palm_capability_keeps_config_registry_and_start(self):
        self.connect_device()
        self.assertIn((p.GET_PALM_CONFIG, b''), self.device.commands)
        self.assertNotIn(p.GET_PALM_AREA, [mid for mid, _ in self.device.commands])
        self.window.algorithm_buttons.button(p.ALGO_PALM).setChecked(True)
        self.settle()
        self.assertIn((p.BIO_REGISTRY, struct.pack('<I', p.ALGO_PALM)), self.device.commands)
        self.assertFalse(self.window.palm_params.isHidden())
        self.window.start_algorithm_headless()
        self.settle()
        self.assertIn((p.PALM_START, b''), self.device.commands)

    def face_result_event(self, frame, attack, *, legacy=False, has_face=True):
        payload = struct.pack('<IIIIiiiiffffiffIfIII', self.device.session, frame, 0,
            int(has_face), 10, 20, 30, 40, .95, 0., 0., 0., 1, .01, .99, 7, .99, 1, 1, 0)
        payload += struct.pack('<i5Ifi5I3fif', 1, 1, 1, 512, 1, 5, .99,
                               0, 0, 0, 0, 0, 0, .99, .99, .99, 0, .99)
        if not legacy:
            payload += struct.pack('<I', attack)
        return p.Frame(p.FACE_RESULT, p.FLAG_EVENT, 0, payload)

    def test_paper_attack_is_independent_of_live_and_rejects_recognition(self):
        self.window.begin_workflow('recognize')
        self.settle()
        recorder = self.window.recorder
        event = self.face_result_event(2, 1)
        self.window.handle_event(event)
        self.assertIn('1', self.window.result_labels['paper_attack'].text())
        self.assertIn('纸张攻击', self.window.result_labels['recognized'].text())
        self.assertIn('paper_attack=1', self.window.log.toPlainText())
        image = p.Frame(0x202, p.FLAG_EVENT, 0, struct.pack('<5I', self.device.session,
                          2, 0, 320, 240) + bytes(320 * 240))
        self.window.handle_event(image)
        self.assertEqual(self.window.result_labels['live'].text(), '通过')
        self.assertEqual(self.window.result_labels['identity'].text(), '未匹配')
        self.assertIn('纸张攻击', self.window.result_labels['filters'].text())
        self.assertIn('纸张攻击', self.window.result_labels['recognized'].text())
        self.assertNotEqual(self.window.preview.face_box[1].name(), '#80d6a7')
        self.window.handle_event(self.device.event(3, 2))
        self.assertIsNone(self.window.workflow)
        self.assertIn('纸张攻击', self.window.flow_status.text())
        self.assertNotIn('识别通过', self.window.flow_status.text())
        summary = json.loads((recorder.path / 'summary.json').read_text(encoding='utf-8'))
        self.assertEqual(summary['metadata']['outcome'], 'failed')
        rows = [json.loads(line) for line in (recorder.path / 'events.jsonl').read_text(encoding='utf-8').splitlines()]
        results = [row['result'] for row in rows if row.get('message_id') == p.FACE_RESULT]
        self.assertEqual(results[0]['paper_attack'], 1)
        self.settle()

    def test_dual_option_requires_capability_and_is_recognize_only(self):
        both = self.window.algorithm_buttons.button(p.ALGO_BOTH)
        self.assertTrue(both.isHidden())
        self.device.capabilities |= p.CAP_BIO_BOTH
        self.window.enable_controls()
        self.assertFalse(both.isHidden())
        both.setChecked(True)
        self.settle()
        self.assertEqual(self.window.algorithm, p.ALGO_BOTH)
        self.assertFalse(self.window.upload.isEnabled())
        self.assertFalse(self.window.register_button.isEnabled())
        with patch.object(Q.QMessageBox, 'question') as confirm, \
                patch.object(Q.QFileDialog, 'getOpenFileName') as choose:
            self.window.begin_workflow('register')
            self.window.register_image()
            confirm.assert_not_called()
            choose.assert_not_called()
        self.assertIsNone(self.window.workflow)
        self.device.capabilities &= ~p.CAP_BIO_BOTH
        self.window.enable_controls()
        self.assertEqual(self.window.algorithm, p.ALGO_FACE)
        self.assertTrue(both.isHidden())

    def test_dual_begin_encodes_two_lane_policies_and_keeps_same_request(self):
        self.device.capabilities |= p.CAP_BIO_BOTH
        self.window.enable_controls()
        self.window.algorithm_buttons.button(p.ALGO_BOTH).setChecked(True)
        self.settle()
        self.window.begin_workflow('recognize')
        self.settle()
        payload = [data for mid, data in self.device.commands
                   if mid == p.CMD_BIO_BEGIN_BOTH]
        self.assertEqual(len(payload), 1)
        self.assertEqual(len(payload[0]), 120)
        self.assertEqual(struct.unpack_from('<2I', payload[0]), (p.ALGO_FACE, 2))
        self.assertEqual(struct.unpack_from('<2I', payload[0], 60), (p.ALGO_PALM, 2))
        session, request = self.device.session, self.device.request
        self.assertEqual(self.window.algorithm, p.ALGO_BOTH)

        def lane_event(lane, outcome, frame=5):
            return p.Frame(p.BIO_WORKFLOW, 2, request, struct.pack(
                '<15I', session, request, frame, lane, 2, outcome, 0, frame, frame, 1,
                2 if outcome == 3 else 0, 0, lane * 7, 0, 0))
        self.window.handle_event(lane_event(p.ALGO_FACE, 3))
        self.assertIsNotNone(self.window.workflow)
        self.assertEqual(self.window.dual_active_lanes, p.ALGO_PALM)
        self.assertEqual(self.window.dual_lane_business[(request, p.ALGO_FACE)]['identity'], 7)
        self.window.handle_event(lane_event(p.ALGO_FACE, 3))
        self.assertEqual(len(self.window.dual_lane_business), 1)
        self.window.handle_event(lane_event(p.ALGO_PALM, 3))
        self.assertIsNone(self.window.workflow)
        self.assertEqual(self.window.dual_business_results[(session, 5, p.ALGO_FACE)]['identity'], 7)
        self.assertEqual(self.window.dual_business_results[(session, 5, p.ALGO_PALM)]['identity'], 14)

    def test_face_first_dual_frame_releases_on_face_and_waits_for_palm_when_no_face(self):
        self.device.capabilities |= p.CAP_BIO_BOTH | p.CAP_BIO_FACE_FIRST_PALM
        self.window.enable_controls()
        self.window.algorithm_buttons.button(p.ALGO_BOTH).setChecked(True)
        self.settle()
        self.window.begin_workflow('recognize')
        self.settle()
        session = self.device.session
        gray = bytes(self.window.width * self.window.height)
        def image(frame):
            return p.Frame(0x202, 2, 0, struct.pack('<5I', session, frame, 0,
                             self.window.width, self.window.height) + gray)

        self.window.frame_requested = True
        self.window.handle_event(image(5))
        self.window.handle_event(self.face_result_event(5, 0, has_face=True))
        self.assertFalse(self.window.frame_requested)
        self.assertIn((session, 5), self.window.dual_released)

        self.window.frame_requested = True
        self.window.handle_event(image(6))
        self.window.handle_event(self.face_result_event(6, 0, has_face=False))
        self.assertTrue(self.window.frame_requested)
        palm_payload = struct.pack('<IIIiiiifiIII', session, 6, 0, 0, 0, 0, 0, 0., 0, 0, 0, 0)
        self.window.handle_event(p.Frame(p.PALM_RESULT, 2, 0, palm_payload))
        self.assertFalse(self.window.frame_requested)
        self.assertIn((session, 6), self.window.dual_released)

    def test_palm_first_dual_frame_releases_on_palm_waits_for_face_and_uses_labels(self):
        self.device.capabilities |= p.CAP_BIO_BOTH | p.CAP_BIO_FACE_FIRST_PALM | p.CAP_BIO_PALM_FIRST_FACE
        self.window.enable_controls()
        self.window.algorithm_buttons.button(p.ALGO_BOTH).setChecked(True)
        self.settle()
        self.window.begin_workflow('recognize')
        self.settle()
        self.assertIn('掌静脉优先', self.window.flow_status.text())
        session = self.device.session
        gray = bytes(self.window.width * self.window.height)
        def image(frame):
            return p.Frame(0x202, 2, 0, struct.pack('<5I', session, frame, 0,
                             self.window.width, self.window.height) + gray)

        self.window.frame_requested = True
        self.window.handle_event(image(5))
        palm_hit = struct.pack('<IIIiiiifiIII', session, 5, 1, 10, 10, 80, 90, 0.9, 0, 0, 0, 0)
        self.window.handle_event(p.Frame(p.PALM_RESULT, 2, 0, palm_hit))
        self.assertFalse(self.window.frame_requested)
        self.assertIn((session, 5), self.window.dual_released)
        self.assertEqual(self.window.result_labels['mode'].text(), '掌静脉优先 · 掌静脉')

        self.window.frame_requested = True
        self.window.handle_event(image(6))
        palm_miss = struct.pack('<IIIiiiifiIII', session, 6, 0, 0, 0, 0, 0, 0., 0, 0, 0, 0)
        self.window.handle_event(p.Frame(p.PALM_RESULT, 2, 0, palm_miss))
        self.assertTrue(self.window.frame_requested)
        self.window.handle_event(self.face_result_event(6, 0, has_face=True))
        self.assertFalse(self.window.frame_requested)
        self.assertIn((session, 6), self.window.dual_released)
        self.assertEqual(self.window.result_labels['mode'].text(), '掌静脉优先 · 人脸')

    def test_dual_frame_renders_one_image_after_both_lane_results(self):
        self.device.capabilities |= p.CAP_BIO_BOTH
        self.window.enable_controls()
        self.window.algorithm_buttons.button(p.ALGO_BOTH).setChecked(True)
        self.settle()
        self.window.begin_workflow('recognize')
        self.settle()
        session, frame = self.device.session, 5
        gray = bytes(self.window.width * self.window.height)
        image = p.Frame(0x202, 2, 0, struct.pack(
            '<5I', session, frame, 0, self.window.width, self.window.height) + gray)
        face = self.face_result_event(frame, 0)
        palm_payload = struct.pack('<IIIiiiifiIII', session, frame, 1, 5, 6, 30, 40, .9, 0, 3, 1, 0)
        palm_payload += struct.pack('<II3fII2f', 1, 7, .91, .80, .11, 1, 2, .95, .88)
        palm = p.Frame(p.PALM_RESULT, 2, 0, palm_payload)
        self.window.frame_requested = True
        self.window.handle_event(image)
        self.assertNotIn((session, frame), self.window.dual_released)
        self.window.handle_event(face)
        self.assertTrue(self.window.frame_requested)
        self.window.handle_event(palm)
        self.assertFalse(self.window.frame_requested)
        self.assertIn((session, frame), self.window.dual_released)
        self.assertEqual(self.window.last_key, (session, frame, 0))
        self.assertIsNotNone(self.window.preview.face_box)
        self.assertEqual(len(self.window._dual_overlay_boxes), 1)
        self.assertIsNotNone(self.window.dual_cards[p.ALGO_FACE][1]['detect'].text())
        self.assertIn('Top1', self.window.dual_cards[p.ALGO_PALM][1]['scores'].text())

    def test_business_paper_reason_survives_results_disabled(self):
        self.window.begin_workflow('recognize')
        self.settle()
        event = self.device.event(7, 2, status=1)
        payload = bytearray(event.payload)
        struct.pack_into('<I', payload, 44, p.BIO_PAPER_ATTACK)
        self.window.handle_event(p.Frame(event.message_id, p.FLAG_EVENT, self.device.request, bytes(payload)))
        self.assertIsNone(self.window.workflow)
        self.assertIn('纸张攻击', self.window.flow_status.text())
        self.assertNotIn('识别通过', self.window.flow_status.text())
        self.settle()

    def test_paper_details_work_without_images_and_legacy_clears_attack(self):
        self.window.start_algorithm_headless()
        self.settle()
        self.window.handle_event(self.face_result_event(1, 1))
        self.assertIn('检测到', self.window.result_labels['paper_attack'].text())
        self.assertIn('纸张攻击', self.window.result_labels['recognized'].text())
        self.window.handle_event(self.face_result_event(2, 0, legacy=True))
        self.assertEqual(self.window.result_labels['paper_attack'].text(), '未检测到')
        self.assertEqual(self.window.result_labels['recognized'].text(), '未发起业务')
        for length in (153, 155, 157):
            with self.subTest(length=length), self.assertRaisesRegex(ValueError, 'face result size'):
                self.window.handle_event(p.Frame(p.FACE_RESULT, p.FLAG_EVENT, 0, bytes(length)))

    def test_algorithm_versions_connect_disconnect_and_legacy(self):
        self.device.face_algorithm_version = 'lsface.venusa.0.0.0007.261204.moss'
        self.device.palm_algorithm_version = 'lspalm.venusa.0.0.0003.0.261207_moss'
        self.connect_device()
        labels = self.window.algorithm_version_labels
        self.assertEqual(labels['face'].text(), self.device.face_algorithm_version)
        self.assertEqual(labels['palm'].text(), self.device.palm_algorithm_version)
        self.window.disconnect()
        self.assertTrue(all(label.text() == '设备未连接' for label in labels.values()))
        self.device = Device()
        self.connect_device()
        self.assertTrue(all(label.text() == '固件未提供' for label in labels.values()))

    def test_measure_window_switch_is_independent_and_respects_auto_mode(self):
        self.device.capabilities |= p.CAP_CAMERA_MEASURE_WINDOW | p.CAP_METERING_STATE
        self.window.capturing = self.device.camera = True
        self.window.image_tuning_enabled = False
        self.window._set_measure_window_ui(True)
        self.assertNotIn('dynamic_measure_window', self.window.camera_preset_widgets)
        self.assertIs(self.window.measure_window_check.parentWidget(),
                      self.window.metering_overlay_check.parentWidget())
        self.device.commands.clear()
        with patch.object(self.window, 'submit', side_effect=lambda work, done: done(work())):
            self.window.measure_window_check.setChecked(False)
        self.assertEqual([mid for mid, _ in self.device.commands],
                         [p.SET_MEASURE_WINDOW, p.GET_MEASURE_WINDOW])
        self.assertFalse(self.device.measure_window_enabled)
        self.assertFalse(self.window.measure_window_enabled)
        self.assertTrue(self.window.metering_overlay_check.isChecked())
        self.device.commands.clear()
        self.window.metering_overlay_check.setChecked(False)
        self.assertEqual(self.device.commands, [])
        self.window.image_tuning_enabled = True
        self.window._update_camera_control_state()
        self.assertFalse(self.window.measure_window_check.isEnabled())
        self.window._set_measure_window_enabled(True)
        self.assertFalse(self.window.measure_window_check.isChecked())
        self.assertEqual(self.device.commands, [])

    def test_measure_window_switch_recovers_actual_state_after_write_error(self):
        self.device.capabilities |= p.CAP_CAMERA_MEASURE_WINDOW
        self.window.capturing = True
        self.window.image_tuning_enabled = False
        original = self.device.command
        def lost_ack(mid, payload=b'', **kwargs):
            result = original(mid, payload, **kwargs)
            if mid == p.SET_MEASURE_WINDOW:
                raise TimeoutError('lost ACK')
            return result
        self.device.command = lost_ack
        self.window._set_measure_window_ui(True)
        with patch.object(self.window, 'submit', side_effect=lambda work, done: done(work())):
            self.window.measure_window_check.setChecked(False)
        self.assertFalse(self.window.measure_window_enabled)
        self.assertFalse(self.window.measure_window_check.isChecked())
        self.assertFalse(self.window.measure_window_change_pending)
        self.device.command = lambda *args, **kwargs: (_ for _ in ()).throw(TimeoutError('offline'))
        with patch.object(self.window, 'submit', side_effect=lambda work, done: done(work())):
            self.window.measure_window_check.setChecked(True)
        self.assertIsNone(self.window.measure_window_enabled)
        self.assertIn('未确认', self.window.measure_window_status.text())
        self.assertFalse(self.window.measure_window_change_pending)

    def test_automatic_mode_blocks_all_manual_camera_writes(self):
        self.device.capabilities |= p.CAP_IMAGE_TUNING | p.CAP_IMAGE_TUNING_CONTROL | p.CAP_CAMERA_REGISTERS
        self.connect_device()
        self.window.capturing = True
        self.window._update_camera_control_state()
        for state in (True, None):
            self.window._set_image_tuning_ui(state)
            self.assertFalse(self.window.camera_reg_write.isEnabled())
            self.assertFalse(self.window.camera_preset_apply.isEnabled())
            self.assertTrue(self.window.camera_reg_read.isEnabled())
            self.assertTrue(all(not w.isEnabled() for w in self.window.camera_preset_widgets.values()))
            before = list(self.device.commands)
            self.window.apply_camera_preset()
            self.window.write_camera_register()
            self.window.reset_camera_controls()
            self.window.apply_camera_controls()
            self.window._camera_register_command(p.CAMERA_REG_WRITE, b'', lambda _: None)
            self.assertEqual(before, self.device.commands)
        self.window._set_image_tuning_ui(False)
        self.assertTrue(self.window.camera_reg_write.isEnabled())
        self.assertTrue(self.window.camera_preset_widgets['fps'].isEnabled())

    def test_preset_fps_scales_exposure_without_rescaling_loaded_values(self):
        self.window._set_image_tuning_ui(False)
        widgets = self.window.camera_preset_widgets
        widgets['fps'].setCurrentIndex(widgets['fps'].findData(24))
        widgets['exposure_lines'].setValue(240)
        widgets['fps'].setCurrentIndex(widgets['fps'].findData(12))
        self.assertEqual(widgets['exposure_lines'].value(), 480)
        self.assertEqual(widgets['exposure_lines'].maximum(), 960)

    def test_image_tuning_switch_is_read_and_written(self):
        self.device.capabilities |= p.CAP_IMAGE_TUNING | p.CAP_IMAGE_TUNING_CONTROL
        self.device.tuning_enabled = False
        self.connect_device()
        self.assertFalse(self.window.image_tuning_check.isChecked())
        self.assertIn((p.GET_IMAGE_TUNING, b''), self.device.commands)
        self.assertFalse(any(mid == p.SET_IMAGE_TUNING for mid, _ in self.device.commands))
        self.window.state = self.device.state = 2
        self.window.enable_controls()
        self.assertTrue(self.window.image_tuning_check.isEnabled())
        self.window.image_tuning_check.setChecked(True)
        self.settle()
        self.assertTrue(self.device.tuning_enabled)
        self.assertIn((p.SET_IMAGE_TUNING, p.encode_image_tuning_enabled(True)), self.device.commands)
        self.window.image_tuning_check.setChecked(False)
        self.settle()
        self.assertFalse(self.device.tuning_enabled)
        self.assertIn((p.SET_IMAGE_TUNING, p.encode_image_tuning_enabled(False)), self.device.commands)

    def test_legacy_tuning_events_do_not_imply_switch_support(self):
        self.device.capabilities |= p.CAP_IMAGE_TUNING
        self.connect_device()
        self.assertFalse(self.window.image_tuning_check.isEnabled())
        self.assertNotIn((p.GET_IMAGE_TUNING, b''), self.device.commands)

    def test_tuning_switch_failure_reads_back_actual_state(self):
        self.device.capabilities |= p.CAP_IMAGE_TUNING | p.CAP_IMAGE_TUNING_CONTROL
        self.connect_device()
        original = self.device.command
        def command(mid, data=b'', **kwargs):
            if mid == p.SET_IMAGE_TUNING:
                raise RuntimeError('rejected')
            return original(mid, data, **kwargs)
        self.device.command = command
        self.window.image_tuning_check.setChecked(False)
        self.settle()
        self.assertTrue(self.window.image_tuning_check.isChecked())
        self.assertTrue(self.device.tuning_enabled)

    def test_tuning_switch_lost_ack_reads_applied_state(self):
        self.device.capabilities |= p.CAP_IMAGE_TUNING | p.CAP_IMAGE_TUNING_CONTROL
        self.connect_device()
        original = self.device.command
        def command(mid, data=b'', **kwargs):
            result = original(mid, data, **kwargs)
            if mid == p.SET_IMAGE_TUNING:
                raise TimeoutError('ack lost')
            return result
        self.device.command = command
        self.window.image_tuning_check.setChecked(False)
        self.settle()
        self.assertFalse(self.window.image_tuning_check.isChecked())
        self.assertFalse(self.device.tuning_enabled)

    def test_legacy_palm_details_does_not_query_new_camera_commands(self):
        self.device.capabilities |= p.CAP_PALM_DETAILS
        original = self.device.command
        def command(mid, data=b'', **kwargs):
            if mid == p.GET_PALM_AREA:
                return struct.pack('<f', .3)
            return original(mid, data, **kwargs)
        self.device.command = command
        self.connect_device()
        mids = [mid for mid, _ in self.device.commands]
        self.assertNotIn(p.GET_MEASURE_WINDOW, mids)
        self.assertNotIn(p.GET_CAMERA_FPS, mids)
        self.assertNotIn(p.GET_CAMERA_TIMING_CAPS, mids)

    def test_unsupported_preset_fps_is_preserved_and_write_rejected(self):
        from tools.smart_door_lock_algo.camera_presets import CameraPreset
        self.window.camera_presets = [CameraPreset('24 fps', fps=24)]
        self.window._refresh_camera_preset_list(0)
        self.window._set_camera_timing_caps(dict(entries=[dict(fps=12, actual_fps_x100=1200, vblank=12)]))
        self.window._load_selected_camera_preset(0)
        self.assertEqual(self.window._camera_preset_from_widgets().fps, 24)
        self.assertIn('不支持', self.window.camera_preset_widgets['fps'].currentText())
        self.device.capabilities |= p.CAP_CAMERA_MEASURE_WINDOW | p.CAP_CAMERA_REGISTERS
        self.window.camera_reg_caps = object()
        self.device.commands.clear()
        self.window.apply_camera_preset()
        self.settle()
        self.assertFalse(self.device.commands)

    def test_disconnect_preserves_offline_preset_editor(self):
        self.window._set_camera_timing_caps(dict(entries=[dict(fps=12, actual_fps_x100=1200, vblank=12)]))
        self.window.disconnect()
        self.assertFalse(self.window.camera_preset_group.isHidden())
        self.assertIsNone(self.window.camera_timing_caps)
        self.assertTrue(self.window.camera_preset_select.isEnabled())
        self.assertFalse(self.window.camera_preset_apply.isEnabled())
        self.assertFalse(self.window.camera_preset_read.isEnabled())

    def connect_device(self):
        self.window.client = None
        with patch.object(self.window, 'selected_port_info', return_value=None), \
                patch('tools.smart_door_lock_algo.gui.Client', return_value=self.device):
            self.window.connect()
            self.settle()
        self.assertIs(self.window.client, self.device)

    def test_connection_reads_each_device_angle_without_setting(self):
        for angle in (0, 90, 180, 270):
            self.device = Device()
            self.device.capabilities |= p.CAP_ALGORITHM_ROTATION
            self.device.rotation = angle
            self.window._set_rotation((angle + 90) % 360)  # Stale previous device state.
            self.connect_device()
            self.assertEqual(self.device.commands[0], (p.GET_ROTATION, b''))
            self.assertEqual(self.window.algorithm_rotation.currentData(), angle)
            self.assertEqual(self.window.preview.rotation, (360-angle) % 360)
            self.assertEqual(self.window.rotation_applied, angle)
            self.assertFalse(any(mid == p.SET_ROTATION for mid, _ in self.device.commands))
            with patch('tools.smart_door_lock_algo.gui.Recorder') as recorder:
                self.window.new_recorder({'mode': 'test'})
                self.assertEqual(recorder.call_args.args[1]['camera_orientation'], angle)
            self.window.disconnect()
            self.assertIsNone(self.window.rotation_applied)
            self.assertEqual(self.window.algorithm_rotation.currentIndex(), -1)
            self.assertEqual(self.window.preview.rotation, 0)

    def test_connection_rotation_failure_keeps_unknown_not_local_default(self):
        self.device.capabilities |= p.CAP_ALGORITHM_ROTATION
        self.device.rotation_error = TimeoutError('angle timeout')
        self.window._set_rotation(270)
        self.connect_device()
        self.assertIsNone(self.window.rotation_applied)
        self.assertEqual(self.window.algorithm_rotation.currentIndex(), -1)
        self.assertEqual(self.window.preview.rotation, 0)
        self.assertIn('读取失败', self.window.rotation_status.text())
        self.assertFalse(any(mid == p.SET_ROTATION for mid, _ in self.device.commands))

    def test_connection_to_legacy_device_clears_previous_orientation(self):
        self.window._set_rotation(90)
        self.connect_device()
        self.assertIsNone(self.window.rotation_applied)
        self.assertEqual(self.window.algorithm_rotation.currentIndex(), -1)
        self.assertEqual(self.window.preview.rotation, 0)
        self.assertFalse(self.window.algorithm_rotation.isEnabled())
        self.assertFalse(any(mid in (p.GET_ROTATION, p.SET_ROTATION) for mid, _ in self.device.commands))

    def test_algorithm_rotation_applies_and_reads_back(self):
        self.device.capabilities |= p.CAP_ALGORITHM_ROTATION
        self.window.algorithm_rotation.setCurrentIndex(3)
        self.settle()
        self.assertEqual(self.window.rotation_applied, 270)
        self.assertEqual(self.window.preview.rotation, 90)
        self.assertIn((p.SET_ROTATION, p.encode_rotation(270)), self.device.commands)
        self.assertIn((p.GET_ROTATION, b''), self.device.commands)
        self.window.state = 2
        self.window.workflow = True
        count = len(self.device.commands)
        self.window._apply_rotation()
        self.assertEqual(len(self.device.commands), count)
        self.window.workflow = None

    def test_camera_orientation_restarts_continuous_engine(self):
        for algorithm, start_command in ((p.ALGO_FACE, p.START_ALGORITHM), (p.ALGO_PALM, p.PALM_START)):
            self.device.capabilities |= p.CAP_ALGORITHM_ROTATION
            self.window.state = self.device.state = 0
            self.window.algorithm_buttons.button(algorithm).setChecked(True)
            self.settle()
            self.window.state = self.device.state = 2
            self.window._set_rotation(0)
            self.device.commands.clear()
            self.window.algorithm_rotation.setCurrentIndex(1)
            self.settle()
            mids = [mid for mid, _ in self.device.commands]
            self.assertEqual(mids[:4], [p.STOP_ALGORITHM, p.SET_ROTATION, p.GET_ROTATION, start_command])
            self.assertEqual(self.window.state, 2)
            self.assertEqual(self.window.rotation_applied, 90)
            self.assertEqual(self.window.preview.rotation, 270)

    def test_readback_does_not_send_another_setting(self):
        self.device.capabilities |= p.CAP_ALGORITHM_ROTATION
        self.window._set_rotation(180)
        self.assertFalse(self.device.commands)
        self.assertFalse(hasattr(self.window, 'preview_rotation'))
        self.assertFalse(hasattr(self.window, 'rotation_apply'))

    def test_old_device_has_no_rotation_commands(self):
        self.device.capabilities &= ~p.CAP_ALGORITHM_ROTATION
        self.window._apply_rotation()
        self.assertFalse(any(mid in (p.SET_ROTATION, p.GET_ROTATION) for mid, _ in self.device.commands))

    def test_dual_start_algorithm_does_not_start_business_workflow(self):
        self.device.capabilities |= p.CAP_BIO_FACE_FIRST_PALM
        self.window.algorithm_buttons.button(p.ALGO_BOTH).setChecked(True)
        self.settle()
        self.window.algorithm_start.click()
        self.settle()
        self.assertIsNone(self.window.workflow)
        self.assertIn(p.START_ALGORITHM, [mid for mid, _ in self.device.commands])
        self.assertNotIn(p.CMD_BIO_BEGIN_BOTH, [mid for mid, _ in self.device.commands])
        subscriptions = [struct.unpack('<I', data)[0]
                         for mid, data in self.device.commands if mid == p.SUBSCRIBE]
        self.assertEqual(subscriptions[-1], 3)

    def test_dual_recognize_starts_business_workflow(self):
        self.device.capabilities |= p.CAP_BIO_FACE_FIRST_PALM
        self.window.algorithm_buttons.button(p.ALGO_BOTH).setChecked(True)
        self.settle()
        self.window.begin_workflow('recognize')
        self.settle()
        self.assertIsNotNone(self.window.workflow)
        self.assertIn(p.CMD_BIO_BEGIN_BOTH, [mid for mid, _ in self.device.commands])

    def test_start_algorithm_preserves_preview_and_recording(self):
        for record in (False, True):
            with self.subTest(record=record):
                self.window.start_stream(record)
                self.settle()
                recorder = self.window.recorder
                self.window.algorithm_start.click()
                self.settle()
                self.assertFalse(self.window.headless_algorithm)
                self.assertEqual(self.window.stream_mode, 'record' if record else 'preview')
                self.assertIs(self.window.recorder, recorder)
                subscriptions = [struct.unpack('<I', data)[0] for mid, data in self.device.commands if mid == p.SUBSCRIBE]
                self.assertEqual(subscriptions[-1], 3)
                self.device.state = 0
                self.window.stop_algorithm()
                self.settle()
                self.assertTrue(self.window.capturing)
                self.assertIs(self.window.recorder, recorder)
                self.window.stop_stream()
                self.settle()

    def test_recognition_completion_preserves_preview_for_continuous_algorithm(self):
        self.window.start_stream(False)
        self.settle()
        self.window.begin_workflow('recognize')
        self.settle()
        self.device.events.append(self.device.event(3, 1))
        self.device.state = 0
        self.settle()

        self.window.algorithm_start.click()
        self.settle()

        self.assertFalse(self.window.headless_algorithm)
        self.assertEqual(self.window.stream_mode, 'preview')
        subscriptions = [struct.unpack('<I', data)[0]
                         for mid, data in self.device.commands if mid == p.SUBSCRIBE]
        self.assertEqual(subscriptions[-1], 3)
        self.assertIn(p.START_ALGORITHM, [mid for mid, _ in self.device.commands])

    def test_preview_can_be_enabled_after_results_only_start(self):
        self.window.start_algorithm_headless()
        self.settle()
        self.window.start_stream(False)
        self.settle()
        self.assertFalse(self.window.headless_algorithm)
        self.assertEqual(self.window.stream_mode, 'preview')
        pixels = bytes([17]) * (320 * 240)
        self.window.handle_event(p.Frame(p.PREVIEW_IMAGE, 2, 0,
            struct.pack('<5I', self.device.session, 1, 0, 320, 240) + pixels))
        self.assertIsNotNone(self.window.preview.image)

    def test_headless_algorithm_starts_input_requests_frames_and_reports_result_rate(self):
        self.window.start_algorithm_headless()
        self.settle()
        self.assertTrue(self.window.headless_algorithm)
        self.assertTrue(self.window.capturing)
        self.assertIn(p.START_ALGORITHM, [mid for mid, _ in self.device.commands])
        self.assertIn(p.NEXT_FRAME, [mid for mid, _ in self.device.commands])
        with patch('tools.smart_door_lock_algo.gui.time.monotonic', return_value=101.0):
            self.window.algorithm_rate_start = 100.0
            self.window.frame_requested = True
            self.window.frame_requested_at = 100.0
            self.window._record_headless_result()
            self.window.frame_requested = True
            self.window.frame_requested_at = 100.1
            self.window._record_headless_result()
            self.window.tick()
        self.assertEqual(self.window.algorithm_result_count, 2)
        self.assertIn('算法结果', self.window.rate_info.text())
        self.assertIn('帧/秒', self.window.rate_info.text())
        self.window.stop_algorithm()
        self.settle()
        self.assertFalse(self.window.headless_algorithm)
        self.assertIn(p.CAMERA_STOP, [mid for mid, _ in self.device.commands])

    def test_metering_overlay_survives_algorithm_restart(self):
        self.assertTrue(self.window.metering_overlay_check.isChecked())
        self.assertTrue(self.window.metering_overlay)
        self.device.capabilities |= p.CAP_METERING_STATE
        self.window.capturing = True
        self.window.state = 2
        self.window.preview.image = object()
        self.window.metering_state = dict(flags=1, known_mask=255, error=0,
            width=640, height=480, values=(90,85,150,175,20,15,40,30),
            revision=1, source=1, read_us=0)
        self.window._sync_metering_ui()
        boxes = self.window.preview.metering_boxes
        self.assertEqual([box[3] for box in boxes], ['大窗口', '小窗口'])
        self.assertEqual([box[2] for box in boxes], [QtCore.Qt.SolidLine, QtCore.Qt.DashLine])
        self.window.metering_overlay_check.setChecked(True)
        self.assertTrue(self.window.metering_overlay)

        # Algorithm stop/start changes the algorithm state but does not stop
        # the camera preview, so the user's overlay preference is retained.
        self.window.state = 0
        self.window._sync_metering_ui()
        self.window.state = 2
        self.window._sync_metering_ui()
        self.assertTrue(self.window.metering_overlay_check.isChecked())
        self.assertTrue(self.window.metering_overlay)

        # An asynchronous camera-state transition must not be interpreted as
        # an explicit preview stop.
        self.window.handle_event(p.Frame(p.CAMERA_STATE, 2, 0, struct.pack('<I', 0)))
        self.window.handle_event(p.Frame(p.CAMERA_STATE, 2, 0, struct.pack('<I', 1)))
        self.assertTrue(self.window.metering_overlay_check.isChecked())
        self.assertEqual(len(self.window.preview.metering_boxes), 2)

    def test_ext2_face_setting_read_save_defaults_and_invalid_order(self):
        self.device.capabilities |= p.CAP_FACE_CONFIG_EXT2 | p.CAP_FACE_RECOG_BLOCK
        tail = (.9, .95, 0, .55, .45, .35, 12.)
        stored = [p.checked_face_config_ext2(face.DEFAULTS, 7, *tail)]
        original = self.device.command
        def command(mid, data=b'', **kwargs):
            if mid == p.GET_CONFIG_EXT2:
                self.device.commands.append((mid, data))
                return stored[0]
            if mid == p.SET_CONFIG_EXT2:
                stored[0] = data
            elif mid == p.DEFAULT_CONFIG:
                stored[0] = p.checked_face_config_ext2(
                    face.DEFAULTS, 5, *p.DEFAULT_FACE_CONFIG_EXT2)
            return original(mid, data, **kwargs)
        self.device.command = command
        self.window.command(face.GET_CONFIG)
        self.settle()
        self.window.enable_controls()
        self.assertFalse(self.window.ext2_params.isHidden())
        self.assertTrue(self.window.ext2_params.isEnabled())
        self.assertAlmostEqual(self.window.cascade_threshold.value(), .9)
        self.assertAlmostEqual(self.window.cascade_high.value(), .95)
        self.assertFalse(self.window.paper_enable.isChecked())
        self.assertAlmostEqual(self.window.paper_out_threshold.value(), .55)
        self.assertAlmostEqual(self.window.paper_pro_threshold.value(), .45)
        self.assertAlmostEqual(self.window.paper_nms_threshold.value(), .35)
        self.assertAlmostEqual(self.window.paper_pixel_size.value(), 12.)
        self.assertFalse(self.window.paper_out_threshold.isEnabled())
        self.assertFalse(self.window.paper_pro_threshold.isEnabled())
        self.assertEqual(self.window.ext2_applied, struct.unpack('<ffIffff', stored[0][44:]))

        self.window.cascade_threshold.setValue(.8)
        self.window.cascade_high.setValue(.99)
        self.window.paper_enable.setChecked(True)
        self.assertTrue(self.window.paper_out_threshold.isEnabled())
        self.assertTrue(self.window.paper_pro_threshold.isEnabled())
        self.window.paper_out_threshold.setValue(.6)
        self.window.paper_pro_threshold.setValue(.4)
        self.window.paper_nms_threshold.setValue(.3)
        self.window.paper_pixel_size.setValue(9.5)
        self.window.apply()
        self.settle()
        self.assertEqual(len(stored[0]), 72)
        saved = struct.unpack('<ffIffff', stored[0][44:])
        self.assertEqual(saved, struct.unpack('<ffIffff', struct.pack(
            '<ffIffff', .8, .99, 1, .6, .4, .3, 9.5)))
        self.assertEqual(self.window.ext2_applied, saved)
        self.assertIn(p.SET_CONFIG_EXT2, [mid for mid, _ in self.device.commands])
        self.assertNotIn(p.GET_CONFIG, [mid for mid, _ in self.device.commands])
        self.assertNotIn(p.GET_CONFIG_EXT, [mid for mid, _ in self.device.commands])

        self.window.cascade_threshold.setValue(.9)
        self.window.cascade_high.setValue(.5)
        command_count = len(self.device.commands)
        self.window.apply()
        self.settle()
        self.assertEqual(len(self.device.commands), command_count)

        defaults_button = next(button for button in self.window.face_config_actions.findChildren(Q.QPushButton)
                               if button.text() == '恢复固件推荐值')
        defaults_button.click()
        self.settle()
        self.assertEqual(stored[0][44:], struct.pack('<ffIffff', .865, .95, 1, .65, .5, .5, 14.))
        self.assertAlmostEqual(self.window.cascade_threshold.value(), .865)
        self.assertAlmostEqual(self.window.cascade_high.value(), .95)
        self.assertTrue(self.window.paper_enable.isChecked())
        self.assertTrue(self.window.paper_out_threshold.isEnabled())
        self.assertAlmostEqual(self.window.paper_out_threshold.value(), .65)
        self.assertAlmostEqual(self.window.paper_nms_threshold.value(), .5)
        self.assertAlmostEqual(self.window.paper_pixel_size.value(), 14.)

    def test_face_config_actions_follow_paper_detection_parameters(self):
        actions = self.window.face_config_actions
        layout = self.window.params.parentWidget().layout()
        face_row = layout.indexOf(self.window.params)
        self.assertGreaterEqual(face_row, 0)
        self.assertEqual(layout.indexOf(self.window.ext2_params), face_row + 1)
        self.assertEqual(layout.indexOf(actions), face_row + 2)
        buttons = actions.findChildren(Q.QPushButton)
        self.assertCountEqual([button.text() for button in buttons], ['读取', '保存', '恢复固件推荐值'])
        self.device.capabilities &= ~p.CAP_FACE_CONFIG_EXT2
        self.device.capabilities |= p.CAP_PALM
        self.window.enable_controls()
        self.assertTrue(self.window.ext2_params.isHidden())
        self.assertFalse(actions.isHidden())
        self.assertTrue(all(button.isEnabled() for button in buttons))
        self.window.algorithm_buttons.button(p.ALGO_PALM).setChecked(True)
        self.assertTrue(actions.isHidden())

    def test_ext2_connection_reads_all_seven_parameters(self):
        self.device.capabilities |= p.CAP_FACE_CONFIG_EXT2 | p.CAP_FACE_RECOG_BLOCK
        stored = p.checked_face_config_ext2(
            face.DEFAULTS, 6, .875, .96, 1, .52, .48, .44, 11.5)
        original = self.device.command
        def command(mid, data=b'', **kwargs):
            if mid == p.GET_CONFIG_EXT2:
                self.device.commands.append((mid, data))
                return stored
            return original(mid, data, **kwargs)
        self.device.command = command
        self.connect_device()
        self.window.enable_controls()
        self.assertIn((p.GET_CONFIG_EXT2, b''), self.device.commands)
        self.assertFalse(any(mid in (p.GET_CONFIG, p.GET_CONFIG_EXT)
                             for mid, _ in self.device.commands))
        self.assertFalse(self.window.ext2_params.isHidden())
        self.assertAlmostEqual(self.window.cascade_threshold.value(), .875)
        self.assertAlmostEqual(self.window.cascade_high.value(), .96)
        self.assertAlmostEqual(self.window.paper_out_threshold.value(), .52)
        self.assertAlmostEqual(self.window.paper_pro_threshold.value(), .48)
        self.assertAlmostEqual(self.window.paper_nms_threshold.value(), .44)
        self.assertAlmostEqual(self.window.paper_pixel_size.value(), 11.5)
        self.assertEqual(self.window.recog_block_size.value(), 6)

    def test_recog_block_connection_reads_44_byte_config(self):
        self.device.capabilities |= p.CAP_FACE_RECOG_BLOCK
        stored = p.checked_face_config(face.DEFAULTS, 9)
        original = self.device.command
        def command(mid, data=b'', **kwargs):
            if mid == p.GET_CONFIG_EXT:
                self.device.commands.append((mid, data))
                return stored
            return original(mid, data, **kwargs)
        self.device.command = command
        self.connect_device()
        self.window.enable_controls()
        self.assertIn((p.GET_CONFIG_EXT, b''), self.device.commands)
        self.assertFalse(any(mid in (p.GET_CONFIG, p.GET_CONFIG_EXT2)
                             for mid, _ in self.device.commands))
        self.assertTrue(self.window.ext2_params.isHidden())
        self.assertTrue(self.window.recog_block_size.isEnabled())
        self.assertEqual(self.window.recog_block_size.value(), 9)

    def test_extended_face_setting_read_save_defaults_and_busy(self):
        self.device.capabilities |= p.CAP_FACE_RECOG_BLOCK
        stored = [p.checked_face_config(face.DEFAULTS, 7)]
        original = self.device.command
        def command(mid, data=b'', **kwargs):
            if mid == p.GET_CONFIG_EXT:
                self.device.commands.append((mid, data))
                return stored[0]
            if mid == p.SET_CONFIG_EXT:
                stored[0] = data
            elif mid == p.DEFAULT_CONFIG:
                stored[0] = p.checked_face_config(face.DEFAULTS, 5)
            return original(mid, data, **kwargs)
        self.device.command = command
        self.window.command(face.GET_CONFIG)
        self.settle()
        self.window.enable_controls()
        self.assertTrue(self.window.recog_block_size.isEnabled())
        self.assertEqual(self.window.recog_block_size.value(), 7)
        self.window.recog_block_size.setValue(2)
        self.window.apply()
        self.settle()
        self.assertEqual(struct.unpack_from('<I', stored[0], 40)[0], 2)
        self.assertEqual(self.window.recog_block_applied, 2)
        self.window.begin_workflow('recognize')
        self.settle()
        self.window.enable_controls()
        self.assertFalse(self.window.recog_block_size.isEnabled())
        self.window.end_workflow()
        self.settle()
        self.window.command(face.DEFAULT_CONFIG)
        self.settle()
        self.assertEqual(self.window.recog_block_size.value(), 5)

    def test_legacy_firmware_uses_40_byte_config_and_disables_new_control(self):
        original = self.device.command
        def command(mid, data=b'', **kwargs):
            if mid == p.GET_CONFIG:
                self.device.commands.append((mid, data))
                return face.checked_config(face.DEFAULTS)
            return original(mid, data, **kwargs)
        self.device.command = command
        self.window.command(face.GET_CONFIG)
        self.settle()
        self.window.enable_controls()
        self.assertFalse(self.window.recog_block_size.isEnabled())
        self.window.apply()
        self.settle()
        writes = [data for mid, data in self.device.commands if mid == p.SET_CONFIG]
        self.assertEqual(len(writes[-1]), 40)
        self.assertFalse(any(mid in (p.GET_CONFIG_EXT, p.SET_CONFIG_EXT) for mid, _ in self.device.commands))
        self.assertTrue(self.window.ext2_params.isHidden())
        self.assertFalse(self.window.ext2_params.isEnabled())

    @classmethod
    def setUpClass(cls):
        cls.app = Q.QApplication.instance() or Q.QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.window = Workbench()
        self.window.timer.stop()
        self.window.output.setText(self.temp.name)
        self.window.speech.mute(True)
        self.device = Device()
        self.window.client = self.device
        self.window._sync_algorithm_capabilities(reset=True)

    def tearDown(self):
        self.window.close()
        self.temp.cleanup()

    def settle(self):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            self.window.tick()
            self.app.processEvents()
            if not self.window.pending and not self.window.business_action and not self.device.events:
                return
            time.sleep(.005)
        self.fail('GUI transaction did not settle')

    def pump_until(self, predicate):
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline and not predicate():
            self.app.processEvents()
            time.sleep(.001)
        self.assertTrue(predicate())

    def attach_manual_camera(self):
        from tools.smart_door_lock_algo.tests.test_manual_exposure import CameraDevice

        hardware = CameraDevice()
        original = self.device.command
        camera_mids = {p.GET_IMAGE_TUNING, p.SET_IMAGE_TUNING, p.GET_CAMERA_FPS,
                       p.SET_CAMERA_FPS, p.GET_CAMERA_CONTROLS, p.CAMERA_REG_READ,
                       p.CAMERA_REG_WRITE, p.SET_CAMERA_CONTROL,
                       p.GET_EXPOSURE_MODE, p.SET_EXPOSURE_MODE}
        hardware.command_order = []

        def command(mid, payload=b'', **kwargs):
            hardware.command_order.append((mid, payload))
            return (hardware.command(mid, payload, **kwargs) if mid in camera_mids else
                    original(mid, payload, **kwargs))

        self.device.command = command
        self.device.capabilities |= (p.CAP_CAMERA_REGISTERS | p.CAP_CAMERA_CONTROLS |
                                     p.CAP_IMAGE_TUNING_CONTROL | p.CAP_FIXED_EXPOSURE)
        self.window._set_camera_reg_caps(p.parse_camera_register_caps(original(p.GET_CAMERA_REG_CAPS)))
        self.window._set_image_tuning_ui(True, True)
        self.window.capturing = self.device.camera = True
        self.window._update_camera_control_state()
        return hardware

    def test_reader_notification_runs_on_gui_thread_without_timer(self):
        observed = []
        original = self.window.handle_event
        def handle(event):
            observed.append(threading.get_ident())
            original(event)
        self.window.handle_event = handle
        self.device.events.append(p.Frame(p.CAMERA_STATE, 2, 0, struct.pack('<I', 1)))
        worker = threading.Thread(target=lambda: self.window._io_ready.emit(self.device))
        worker.start(); worker.join()
        self.assertFalse(self.window.capturing)
        self.pump_until(lambda: self.window.capturing)
        self.assertEqual(observed, [threading.get_ident()])

    def test_future_completion_does_not_wait_for_periodic_timer(self):
        received = []
        self.window.submit(lambda: 42, received.append)
        self.pump_until(lambda: received == [42])
        self.assertIsNone(self.window.pending)

    def test_stale_reader_notification_is_ignored(self):
        self.window._io_ready.emit(self.device)
        self.window.client = Device()
        with patch.object(self.window, 'tick') as tick:
            for _ in range(4):
                self.app.processEvents()
            tick.assert_not_called()

    def test_wakeups_do_not_issue_duplicate_frame_credit(self):
        self.window.state = 2
        self.window.capturing = True
        self.window.request_frame()
        for _ in range(100):
            self.window._io_ready.emit(self.device)
        self.pump_until(lambda: self.window.frame_pending is None)
        self.assertTrue(self.window.frame_requested)
        self.assertEqual(sum(mid == p.NEXT_FRAME for mid, _ in self.device.commands), 1)

    def test_reference_layout_preview_is_independent(self):
        self.assertEqual(self.window.settings.applicationName(), 'SmartDoorLockWorkbench')
        self.assertEqual(self.window.workspace.count(), 2)
        self.assertEqual(self.window.vertical.count(), 2)
        self.assertEqual(self.window.main_splitter.count(), 2)
        self.assertFalse(self.window.header.findChild(Q.QLabel, 'title').isVisible())
        self.assertEqual(self.window.port.width(), 132)
        self.assertEqual(self.window.port.lineEdit().cursorPosition(), 0)
        self.assertEqual([self.window.control_tabs.tabText(i) for i in range(self.window.control_tabs.count())],
                         ['算法', '业务参数', '摄像头调节', '手动曝光'])
        self.window.show()
        self.app.processEvents()
        self.assertIs(self.window.port.parentWidget(), self.window.connect_button.parentWidget())
        self.window.control_tabs.setCurrentIndex(2)
        self.app.processEvents()
        self.assertTrue(self.window.camera_reg_group.isVisible())
        face_group = self.window.business_params[p.ALGO_FACE].group
        palm_group = self.window.business_params[p.ALGO_PALM].group
        self.assertEqual(face_group.layout().itemAt(0, Q.QFormLayout.LabelRole).widget().text(), '比对阈值')
        self.assertEqual(palm_group.layout().itemAt(0, Q.QFormLayout.LabelRole).widget().text(), 'Top1 通过阈值')
        self.window.resize(1440, 920)
        self.window.show()
        self.app.processEvents()
        self.window._restore_workspace_sizes()
        self.assertGreaterEqual(self.window.workspace.sizes()[0], 440)
        camera_page = self.window.control_tabs.widget(2)
        self.assertGreaterEqual(max(camera_page.minimumWidth(), camera_page.minimumSizeHint().width()), 431)
        self.assertGreaterEqual(self.window.vertical.sizes()[0], self.window.vertical.sizes()[1] * 2)
        self.window.set_preview_mode(True)
        self.window.set_preview_mode(False)
        self.assertEqual(self.device.commands, [])
        self.window.start_stream(False)
        self.settle()
        self.assertTrue(self.window.capturing)
        self.assertIsNone(self.window.recorder)
        self.assertFalse(list(Path(self.temp.name).iterdir()))

    def test_first_show_algorithm_page_fits_without_tab_switch(self):
        self.window.resize(1440, 920)
        self.window.show()
        for index in (0, 2, 0):
            self.window.control_tabs.setCurrentIndex(index)
            for _ in range(20):
                self.app.processEvents()
            scroll = self.window.findChild(Q.QScrollArea, 'leftControlTabsScroll')
            self.assertLessEqual(self.window.control_tabs.width(), scroll.viewport().width())
            if index == 0:
                page = self.window.control_tabs.widget(0)
                self.assertLess(self.window.params.geometry().right(), page.width())

    def test_preset_read_and_apply_use_p1_configuration(self):
        from tools.smart_door_lock_algo.tests.test_camera_presets import PresetReadDevice
        from tools.smart_door_lock_algo.camera_presets import CameraPreset
        sensor = PresetReadDevice()
        original = self.device.command
        def command(mid, payload=b'', **kwargs):
            if mid in (p.SET_MEASURE_WINDOW, p.GET_MEASURE_WINDOW):
                raise AssertionError('Camera presets must not touch the independent window switch')
            if mid in (p.CAMERA_REG_READ, p.GET_CAMERA_FPS, p.GET_MEASURE_WINDOW):
                return sensor.command(mid, payload)
            if mid == p.CAMERA_REG_WRITE:
                fields = struct.unpack('<6I', payload)
                sensor.registers[fields[3], fields[4]] = fields[5]
                return payload
            if mid == p.SET_CAMERA_CONTROL:
                control, value = struct.unpack('<Ii', payload)
                if control == p.CAMERA_EXPOSURE:
                    sensor.set_exposure(value)
            if mid == p.SET_CAMERA_FPS:
                sensor.fps = struct.unpack('<I', payload)[0]
            return original(mid, payload, **kwargs)
        self.device.command = command
        self.device.capabilities |= p.CAP_CAMERA_REGISTERS | p.CAP_CAMERA_MEASURE_WINDOW
        caps = p.parse_camera_register_caps(original(p.GET_CAMERA_REG_CAPS))
        self.window._set_camera_reg_caps(caps)
        self.window.image_tuning_enabled = False
        self.window.capturing = self.device.camera = True
        self.window.camera_presets = [CameraPreset('test', exposure_lines=480, fps=24)]
        self.window._refresh_camera_preset_list(0)
        self.assertIsInstance(self.window.camera_actual_exposure, Q.QLabel)
        self.assertEqual(self.window.camera_actual_exposure.text(), '—')
        # Execute the actual worker and completion callback deterministically.
        with patch.object(self.window, 'submit', side_effect=lambda work, done: done(work())),                 patch.object(self.window, 'log_event') as log:
            self.window.read_camera_preset()
            self.assertEqual(self.window.camera_preset_widgets['exposure_lines'].value(), 480)
            self.assertEqual(self.window.camera_preset_widgets['contrast_d3'].value(), 0x20)
            self.assertEqual(self.window.camera_preset_widgets['contrast_center_d4'].value(), 0x60)
            self.assertEqual(self.window.camera_actual_exposure.text(), '768 行')
            self.assertNotIn('actual_exposure', self.window._camera_preset_from_widgets().to_dict())
            sensor.registers[0, 4] = 1
            self.window.camera_preset_widgets['contrast_d3'].setValue(0x80)
            self.window.camera_preset_widgets['contrast_center_d4'].setValue(0x90)
            self.window.apply_camera_preset()
            self.assertEqual(sensor.registers[0, 0xd3], 0x80)
            self.assertEqual(sensor.registers[0, 0xd4], 0x90)
            self.assertEqual(self.window.camera_actual_exposure.text(), '768 行')
            self.assertTrue(any('曝光配置读回 480' in call.args[0] for call in log.call_args_list))
            sensor.registers[1, 0x32] = 0
            with self.assertRaises(ValueError):
                self.window.read_camera_preset()
            self.assertEqual(self.window.camera_preset_widgets['exposure_lines'].value(), 480)
            self.assertEqual(self.window.camera_actual_exposure.text(), '—')
        reads = [struct.unpack('<6I', payload)[3:5] for mid, payload in sensor.commands
                 if mid == p.CAMERA_REG_READ]
        self.assertIn((0, 3), reads)
        self.assertIn((0, 4), reads)

    def test_camera_register_read_write(self):
        self.window.image_tuning_enabled = False
        self.window.show()
        self.app.processEvents()
        caps = p.parse_camera_register_caps(self.device.command(p.GET_CAMERA_REG_CAPS))
        self.window._set_camera_reg_caps(caps)
        self.device.camera = True
        self.window.capturing = True
        self.window._update_camera_control_state()
        scroll = self.window.control_panel.verticalScrollBar()
        initial_scroll = min(20, scroll.maximum())
        scroll.setValue(initial_scroll)
        self.window.camera_reg_addr.setValue(0xf0)
        self.window.read_camera_register()
        self.settle()
        self.assertEqual(self.window.camera_reg_data.value(), 0x9d)
        self.assertEqual(scroll.value(), initial_scroll)
        self.window.camera_reg_addr.setValue(0xd5)
        self.window.camera_reg_data.setValue(0x20)
        self.window.write_camera_register()
        self.settle()
        self.assertEqual(self.device.registers[0xd5], 0x20)
        self.assertEqual(scroll.value(), initial_scroll)

    def test_manual_exposure_tab_writes_and_restores_mode(self):
        from tools.smart_door_lock_algo.tests.test_manual_exposure import CameraDevice

        self.assertIsNotNone(getattr(self.window, 'manual_exposure_mode', None))
        hardware = CameraDevice()
        original = self.device.command
        camera_mids = {p.GET_IMAGE_TUNING, p.SET_IMAGE_TUNING, p.GET_CAMERA_FPS,
                       p.SET_CAMERA_FPS,
                       p.GET_CAMERA_CONTROLS, p.CAMERA_REG_READ, p.CAMERA_REG_WRITE,
                       p.SET_CAMERA_CONTROL, p.GET_EXPOSURE_MODE, p.SET_EXPOSURE_MODE}

        def command(mid, payload=b'', **kwargs):
            if mid in camera_mids:
                return hardware.command(mid, payload, **kwargs)
            return original(mid, payload, **kwargs)

        self.device.command = command
        self.device.capabilities |= (p.CAP_CAMERA_REGISTERS | p.CAP_CAMERA_CONTROLS |
                                     p.CAP_CAMERA_MEASURE_WINDOW | p.CAP_IMAGE_TUNING_CONTROL |
                                     p.CAP_FIXED_EXPOSURE)
        self.window._set_camera_reg_caps(p.parse_camera_register_caps(original(p.GET_CAMERA_REG_CAPS)))
        self.window._set_image_tuning_ui(True, True)
        self.assertFalse(self.window.manual_exposure_mode.isEnabled())
        self.window.capturing = self.device.camera = True
        self.window._update_camera_control_state()
        self.assertTrue(self.window.manual_exposure_mode.isEnabled())

        with patch.object(self.window, 'submit', side_effect=lambda work, done: done(work())):
            self.window.manual_exposure_mode.setChecked(True)
            self.assertFalse(hardware.tuning)
            self.assertEqual(hardware.registers[0, 0x4f], 0xa4)
            self.assertFalse(hasattr(self.window, 'manual_exposure_aec'))
            self.assertFalse(hasattr(self.window, 'manual_exposure_registers'))
            self.assertEqual(len(self.window.manual_exposure_group.findChildren(Q.QSlider)), 4)
            self.assertTrue(self.window.manual_exposure_slider.isEnabled())
            self.assertTrue(self.window.manual_gain_registers[0x70].slider.isEnabled())
            self.assertTrue(self.window.manual_exposure_fps.isEnabled())
            self.assertFalse(self.window.image_tuning_check.isEnabled())
            self.assertFalse(self.window.camera_preset_apply.isEnabled())
            self.assertEqual(self.window.manual_exposure_slider.value(), 240)

            before = sum(mid == p.SET_EXPOSURE_MODE for mid, _ in hardware.commands)
            self.window.manual_exposure_slider.setValue(300)
            self.assertEqual(sum(mid == p.SET_EXPOSURE_MODE for mid, _ in hardware.commands), before)
            self.window.manual_exposure_slider.sliderReleased.emit()
            self.assertEqual(hardware.fixed_lines, 300)
            self.assertEqual(sum(mid == p.SET_EXPOSURE_MODE for mid, _ in hardware.commands), before + 1)
            self.assertIn('300', self.window.manual_exposure_actual.text())

            self.assertIsNotNone(getattr(self.window, 'manual_exposure_fps', None))
            self.window.manual_exposure_fps.setCurrentIndex(
                self.window.manual_exposure_fps.findData(12))
            self.assertEqual(hardware.fps, 12)
            self.assertEqual(hardware.fixed_lines, 600)
            self.assertEqual(self.window.manual_exposure_slider.maximum(), 960)

            self.window.manual_exposure_mode.setChecked(False)
            self.assertTrue(hardware.tuning)
            self.assertEqual(hardware.registers[0, 0x4f], 0xa5)
            self.assertFalse(self.window.manual_exposure_slider.isEnabled())

    def test_manual_exposure_failed_entry_does_not_claim_active_mode(self):
        from tools.smart_door_lock_algo.tests.test_manual_exposure import CameraDevice

        self.assertIsNotNone(getattr(self.window, 'manual_exposure_mode', None))
        hardware = CameraDevice()
        hardware.fail_aec_write = True
        original = self.device.command
        camera_mids = {p.GET_IMAGE_TUNING, p.SET_IMAGE_TUNING, p.GET_CAMERA_FPS,
                       p.GET_CAMERA_CONTROLS, p.CAMERA_REG_READ, p.CAMERA_REG_WRITE,
                       p.GET_EXPOSURE_MODE, p.SET_EXPOSURE_MODE}
        self.device.command = lambda mid, payload=b'', **kwargs: (
            hardware.command(mid, payload, **kwargs) if mid in camera_mids else
            original(mid, payload, **kwargs))
        self.device.capabilities |= (p.CAP_CAMERA_REGISTERS | p.CAP_CAMERA_CONTROLS |
                                     p.CAP_IMAGE_TUNING_CONTROL | p.CAP_FIXED_EXPOSURE)
        self.window._set_camera_reg_caps(p.parse_camera_register_caps(original(p.GET_CAMERA_REG_CAPS)))
        self.window._set_image_tuning_ui(True, True)
        self.window.capturing = self.device.camera = True
        self.window._update_camera_control_state()
        with patch.object(self.window, 'submit', side_effect=lambda work, done: done(work())):
            self.window.manual_exposure_mode.setChecked(True)
        self.assertFalse(self.window.manual_exposure_mode.isChecked())
        self.assertFalse(self.window.manual_exposure_slider.isEnabled())
        self.assertTrue(hardware.tuning)
        self.assertIn('失败', self.window.manual_exposure_status.text())

    def test_manual_gain_sliders_apply_during_drag_and_restore_on_exit(self):
        hardware = self.attach_manual_camera()
        with patch.object(self.window, 'submit', side_effect=lambda work, done: done(work())):
            self.window.manual_exposure_mode.setChecked(True)
            self.assertEqual(hardware.registers[0, 0x4f], 0xa4)
            self.assertTrue(self.window.manual_exposure_fps.isEnabled())
            self.assertTrue(self.window.manual_exposure_slider.isEnabled())
            self.window.manual_exposure_slider.setValue(300)
            self.pump_until(lambda: hardware.fixed_lines == 300)
            self.window.manual_gain_registers[0x70].slider.setValue(0x35)
            self.pump_until(lambda: hardware.registers[0, 0x70] == 0x35)
            self.window.manual_gain_registers[0x71].slider.setValue(0x50)
            self.pump_until(lambda: hardware.registers[0, 0x71] == 0x50)
            self.assertEqual(hardware.fixed_lines, 300)
            self.assertEqual(hardware.registers[0, 0x04], 44)
            self.assertEqual(hardware.registers[1, 0x2c], 240)
            self.window.manual_exposure_mode.setChecked(False)
            self.assertEqual(hardware.registers[0, 0x4f], 0xa5)
            self.assertEqual((hardware.registers[0, 0x70], hardware.registers[0, 0x71]),
                             (0x45, 0x60))
            self.assertFalse(self.window.manual_gain_registers[0x70].slider.isEnabled())

    def test_manual_drag_keeps_latest_value_while_serial_command_is_busy(self):
        hardware = self.attach_manual_camera()
        with patch.object(self.window, 'submit', side_effect=lambda work, done: done(work())):
            self.window.manual_exposure_mode.setChecked(True)
        queued = []

        def delayed(work, done):
            self.window.pending = (object(), done)
            queued.append((work, done))

        with patch.object(self.window, 'submit', side_effect=delayed):
            slider = self.window.manual_gain_registers[0x70].slider
            slider.setValue(0x35)
            self.window._flush_manual_exposure_change()
            self.assertEqual(len(queued), 1)
            slider.setValue(0x3d)
            slider.setValue(0x55)
            self.window._flush_manual_exposure_change()
            self.assertEqual(len(queued), 1)
            self.window.pending = None
            work, done = queued.pop(0)
            done(work())
            self.assertEqual(slider.value(), 0x55)
            self.window._flush_manual_exposure_change()
            self.assertEqual(len(queued), 1)
            self.window.pending = None
            work, done = queued.pop(0)
            done(work())
        self.window.manual_exposure_timer.stop()
        self.assertEqual(hardware.registers[0, 0x70], 0x55)
        writes = [p.CAMERA_REG_REQUEST.unpack(payload)[-1] for mid, payload in hardware.commands
                  if mid == p.CAMERA_REG_WRITE and p.CAMERA_REG_REQUEST.unpack(payload)[3:5] == (0, 0x70)]
        self.assertEqual(writes[-2:], [0x35, 0x55])

    def test_disconnect_restores_manual_exposure_before_closing_port(self):
        from tools.smart_door_lock_algo.tests.test_manual_exposure import CameraDevice

        hardware = CameraDevice()
        original = self.device.command
        camera_mids = {p.GET_IMAGE_TUNING, p.SET_IMAGE_TUNING, p.GET_CAMERA_FPS,
                       p.GET_CAMERA_CONTROLS, p.CAMERA_REG_READ, p.CAMERA_REG_WRITE,
                       p.SET_CAMERA_CONTROL, p.GET_EXPOSURE_MODE, p.SET_EXPOSURE_MODE}
        self.device.command = lambda mid, payload=b'', **kwargs: (
            hardware.command(mid, payload, **kwargs) if mid in camera_mids else
            original(mid, payload, **kwargs))
        self.device.capabilities |= (p.CAP_CAMERA_REGISTERS | p.CAP_CAMERA_CONTROLS |
                                     p.CAP_IMAGE_TUNING_CONTROL | p.CAP_FIXED_EXPOSURE)
        self.window._set_camera_reg_caps(p.parse_camera_register_caps(original(p.GET_CAMERA_REG_CAPS)))
        self.window._set_image_tuning_ui(True, True)
        self.window.capturing = self.device.camera = True
        self.window._update_camera_control_state()

        with patch.object(self.window, 'submit', side_effect=lambda work, done: done(work())):
            self.window.manual_exposure_mode.setChecked(True)
            self.assertFalse(hardware.tuning)
            self.window.disconnect()
        self.assertTrue(self.device.closed)
        self.assertTrue(hardware.tuning)
        self.assertEqual(hardware.registers[0, 0x4f], 0xa5)

    def test_manual_fps_options_follow_device_timing_caps(self):
        self.window._set_camera_timing_caps({'entries': (
            {'fps': 24, 'actual_fps_x100': 2400, 'vblank': 12},
            {'fps': 12, 'actual_fps_x100': 1200, 'vblank': 256},
        )})
        self.assertEqual([self.window.manual_exposure_fps.itemData(i)
                          for i in range(self.window.manual_exposure_fps.count())], [24, 12])

    def test_fixed_mode_fps_scales_slider_and_updates_limit(self):
        hardware = self.attach_manual_camera()
        with patch.object(self.window, 'submit', side_effect=lambda work, done: done(work())):
            self.window.manual_exposure_mode.setChecked(True)
            self.assertTrue(self.window.manual_exposure_fps.isEnabled())
            slider = self.window.manual_exposure_slider
            slider.setValue(400)
            slider.sliderReleased.emit()
            self.window.manual_exposure_fps.setCurrentIndex(
                self.window.manual_exposure_fps.findData(12))
            self.assertEqual((hardware.fps, slider.maximum(), slider.value()), (12, 960, 800))
            slider.setValue(600)
            slider.sliderReleased.emit()
            self.window.manual_exposure_fps.setCurrentIndex(
                self.window.manual_exposure_fps.findData(24))
            self.assertEqual((hardware.fps, slider.maximum(), slider.value()), (24, 480, 300))

    def test_stop_preview_restores_manual_mode_before_camera_stop(self):
        hardware = self.attach_manual_camera()
        with patch.object(self.window, 'submit', side_effect=lambda work, done: done(work())):
            self.window.manual_exposure_mode.setChecked(True)
            self.assertFalse(hardware.tuning)
            self.window.stop_stream()
        self.assertTrue(hardware.tuning)
        self.assertFalse(self.device.camera)
        order = hardware.command_order
        self.assertLess(order.index((p.SET_IMAGE_TUNING, p.encode_image_tuning_enabled(True))),
                        next(i for i, (mid, _) in enumerate(order) if mid == p.CAMERA_STOP))

    def test_close_restores_manual_mode_before_port_close(self):
        hardware = self.attach_manual_camera()
        with patch.object(self.window, 'submit', side_effect=lambda work, done: done(work())):
            self.window.manual_exposure_mode.setChecked(True)
        self.assertFalse(hardware.tuning)
        self.window.show()
        self.window.close()
        self.assertTrue(hardware.tuning)
        self.assertTrue(self.device.closed)

    def test_disconnect_button_closes_device(self):
        self.window.enable_controls()
        self.window.disconnect_button.click()
        self.assertIsNone(self.window.client)
        self.assertTrue(self.device.closed)

    def test_image_registration_requires_preview_confirmation(self):
        from PIL import Image
        from tools.smart_door_lock_algo.registration_image import prepare_image
        path = Path(self.temp.name) / 'input.png'
        source = Image.new('RGB', (640, 480), (80, 120, 160))
        source.save(path)
        self.device.capabilities |= p.CAP_ALGORITHM_ROTATION
        self.device.rotation = 90
        expected = prepare_image(source, 320, 240, 90)
        for accept in (False, True):
            self.device.commands.clear()
            def confirm(name, data, orientation):
                self.assertEqual(data, expected)
                self.assertEqual(orientation, 90)
                self.assertEqual(self.device.commands, [(p.GET_ROTATION, b'')])
                return accept
            with patch.object(Q.QFileDialog, 'getOpenFileName', return_value=(str(path), '')), \
                    patch.object(self.window, 'confirm_registration_image', side_effect=confirm):
                self.window.register_image()
                self.settle()
            if not accept:
                self.assertIsNone(self.window.workflow)
                self.assertIsNone(self.window.recorder)
                self.assertEqual(self.device.commands, [(p.GET_ROTATION, b'')])
            else:
                uploaded = [data for mid, data in self.device.commands if mid == p.REGISTER_IMAGE]
                self.assertEqual(uploaded, [struct.pack('<HH', 320, 240) + expected])
                self.assertEqual(sum(mid == p.GET_ROTATION for mid, _ in self.device.commands), 2)
                self.assertEqual(self.window.recorder.metadata['image_camera_orientation'], 90)

    def test_image_orientation_changed_after_confirmation_aborts(self):
        self.device.capabilities |= p.CAP_ALGORITHM_ROTATION
        self.device.rotation = 180
        self.window.begin_workflow('register', image=bytes(320*240), image_orientation=90)
        self.settle()
        self.assertFalse(any(mid in (p.BIO_BEGIN, p.REGISTER_IMAGE) for mid, _ in self.device.commands))

    def test_image_angle_read_failure_prevents_preview_and_upload(self):
        self.device.capabilities |= p.CAP_ALGORITHM_ROTATION
        self.device.rotation_error = TimeoutError('angle read failed')
        with patch.object(Q.QFileDialog, 'getOpenFileName', return_value=('unused.png', '')), \
                patch.object(self.window, 'confirm_registration_image') as confirm:
            self.window.register_image()
            self.settle()
            confirm.assert_not_called()
        self.assertFalse(any(mid in (p.BIO_BEGIN, p.REGISTER_IMAGE) for mid, _ in self.device.commands))
        self.assertIsNone(self.window.recorder)

    def test_palm_comparison_survives_frame_render_and_terminal(self):
        self.window.algorithm_buttons.button(p.ALGO_PALM).setChecked(True)
        self.settle()
        self.window.begin_workflow('recognize')
        self.settle()
        def comparison(outcome, frame, score, matched):
            event = self.device.event(outcome, frame)
            return p.Frame(event.message_id, event.flags, event.sequence,
                           event.payload + struct.pack('<IfI', 0, score, matched))
        self.window.handle_event(comparison(1, 1, -.125, 0))
        label = self.window.result_labels['palm_compare']
        self.assertIn('Top1 -0.125', label.text())
        self.assertIn('未匹配', label.text())
        self.window.show_frame((self.device.session, 1, 0), bytes(320 * 240),
            dict(algorithm=2, has_palm=1, x=1, y=2, w=30, h=40, score=.95, feature_count=128))
        self.assertIn('检测 0.950', self.window.result_labels['scores'].text())
        self.assertIn('Top1 -0.125', label.text())
        self.window.handle_event(comparison(3, 2, .835, 1))
        self.assertIsNone(self.window.workflow)
        self.assertIn('Top1 0.835', label.text())
        self.assertIn('确认 ID 0', label.text())
        self.assertIn(f'{self.device.session} / 2', label.text())
        self.window.handle_event(comparison(1, 1, .1, 0))
        self.assertIn('Top1 0.835', label.text())

    def test_palm_quality_progress_uses_device_event(self):
        self.window.algorithm_buttons.button(p.ALGO_PALM).setChecked(True)
        self.settle()
        self.window.begin_workflow('register')
        self.settle()
        event = self.device.event(1, 2)
        payload = event.payload + struct.pack('<IfIff', 0, 0, 0, 0, 0)
        payload += struct.pack('<I3f2I', 1, .9, .8, .95, 2, 4)
        self.window.handle_event(p.Frame(p.BIO_WORKFLOW, 2, self.device.request, payload))
        self.assertIn('左右手变化', self.window.flow_status.text())
        self.assertIn('最佳 0.950', self.window.flow_status.text())
        self.assertIn('左手', self.window.flow_status.text())

    def test_palm_algorithm_only_shows_frame_comparison(self):
        self.window.algorithm_buttons.button(p.ALGO_PALM).setChecked(True)
        self.settle()
        base = struct.pack('<IIIiiiifiIII', 10, 1, 1, 1, 2, 30, 40, .95, 0, 128, 1, 0)
        detail = base + struct.pack('<II3fI', 1, 7, -.125, -.2, .1, 1)
        detail += struct.pack('<I2f2fI', 2, .9, .8, .14, .12, 1)
        detail += struct.pack('<I', 2)
        detail += struct.pack('<iiff', 11, 22, .91, .8)
        detail += struct.pack('<iiff', 33, 44, .81, .7)
        detail += bytes(5 * 16)
        result = p.parse_palm_result(detail)
        result['algorithm'] = p.ALGO_PALM
        self.window.show_frame((10, 1, 0), bytes(320 * 240), result)
        label = self.window.result_labels['palm_compare']
        self.assertIn('(11, 22)', self.window.result_labels['palm_keypoints'].text())
        self.assertIn('可见 0.70', self.window.result_labels['palm_keypoints'].text())
        self.assertIn('Top1 -0.125', label.text())
        self.assertIn('候选 ID 7', label.text())
        result.update(comparison_valid=0, compare_count=0)
        self.window.show_frame((10, 2, 0), bytes(320 * 240), result)
        self.assertEqual(label.text(), '无可比对模板')
        self.window.business_params[p.ALGO_PALM].match_threshold.setValue(.8)
        for frame, score, valid, color in ((3, .79, 1, '#ffcc66'), (4, .8, 1, '#ffcc66'),
                                           (5, .9, 1, '#ffcc66'), (6, .9, 0, '#ffcc66'),
                                           (7, .7, 1, '#ffcc66')):
            result.update(compare_score=score, comparison_valid=valid, compare_count=1)
            self.window.show_frame((10, frame, 0), bytes(320 * 240), result)
            self.assertEqual(self.window.preview.face_box[1].name(), color)
            self.assertEqual(self.window.result_labels['recognized'].text(), '未发起业务')
            if color == '#80d6a7':
                self.assertIn('确认 ID 7', label.text())

    def test_palm_candidate_diagnostics_do_not_imply_confirmation(self):
        self.window.algorithm_buttons.button(p.ALGO_PALM).setChecked(True)
        self.settle()
        self.window.business_params[p.ALGO_PALM].match_threshold.setValue(.65)
        result = dict(algorithm=2, has_palm=1, x=1, y=2, w=30, h=40,
                      score=.95, feature_count=128, compare_count=2,
                      comparison_valid=1, candidate_id=0, matched=0)
        cases = ((.9, .9, '待业务确认'), (.65, .11, '待业务确认'),
                 (.9, .10, '间隔不足'), (.64, .2, '相似度不足'),
                 (.9, None, '缺少间隔信息'))
        for frame, (score, margin, expected) in enumerate(cases, 1):
            result['compare_score'] = score
            result.pop('margin', None)
            if margin is not None:
                result['margin'] = margin
            self.window.show_frame((100, frame, 0), bytes(320*240), result)
            self.assertIn(expected, self.window.result_labels['palm_compare'].text())
            self.assertEqual(self.window.result_labels['recognized'].text(), '未发起业务')
            self.assertEqual(self.window.preview.face_box[1].name(), '#ffcc66')

    def test_recording_uses_readback_area_not_unsent_edit(self):
        original = self.device.command
        applied = [.30]
        def command(mid, data=b'', **kwargs):
            if mid == p.GET_PALM_AREA:
                return struct.pack('<f', applied[0])
            if mid == p.SET_PALM_AREA:
                applied[0] = struct.unpack('<f', data)[0]
                return b''
            return original(mid, data, **kwargs)
        self.device.command = command
        self.window.algorithm_buttons.button(p.ALGO_PALM).setChecked(True)
        self.settle()
        self.window.command(p.GET_PALM_AREA)
        self.settle()
        self.window.palm_area.setValue(10)
        self.window.begin_workflow('register')
        self.settle()
        self.assertAlmostEqual(self.window.recorder.metadata['palm_minimum_area_ratio'], .30)
        self.window.end_workflow()
        self.settle()
        self.window.palm_area_apply.click()
        self.settle()
        self.assertAlmostEqual(self.window.palm_area_applied, .10)
        self.window.palm_area.setValue(20)
        self.window.begin_workflow('register')
        self.settle()
        self.assertAlmostEqual(self.window.recorder.metadata['palm_minimum_area_ratio'], .10)

    def test_palm_green_box_requires_confirmation_for_same_frame(self):
        self.window.algorithm_buttons.button(p.ALGO_PALM).setChecked(True)
        self.settle()
        for event_first in (False, True):
            self.window.begin_workflow('recognize')
            self.settle()
            session = self.device.session
            result = dict(algorithm=2, has_palm=1, x=1, y=2, w=30, h=40,
                          score=.95, feature_count=128, compare_count=1)
            self.window.show_frame((session, 1, 0), bytes(320 * 240), result)
            self.assertEqual(self.window.preview.face_box[1].name(), '#ffcc66')
            if event_first:
                self.window.handle_event(self.device.event(3, 2))
                self.assertEqual(self.window.preview.face_box[1].name(), '#ffcc66')
            self.window.show_frame((session, 2, 0), bytes(320 * 240), result)
            if not event_first:
                self.assertEqual(self.window.preview.face_box[1].name(), '#ffcc66')
                self.window.handle_event(self.device.event(3, 2))
            self.assertEqual(self.window.preview.face_box[1].name(), '#80d6a7')
            self.assertEqual(self.window.result_labels['recognized'].text(), '已通过')
            self.window.show_frame((session, 3, 0), bytes(320 * 240), result)
            self.assertEqual(self.window.preview.face_box[1].name(), '#ffcc66')
            self.window.clear_frames()
            self.assertIsNone(self.window.palm_confirmation)
            self.device.state = 0
            self.settle()

    def test_face_guidance_uses_device_stage_and_matching_frame(self):
        self.window.begin_workflow('register')
        self.settle()
        self.assertIn('第 1/4 步', self.window.flow_status.text())
        self.assertIn('目标 ≥ +15°', self.window.flow_status.text())
        event = self.device.event(1, 7)
        fields = list(struct.unpack('<15I', event.payload))
        fields[6], fields[8] = 2, 4
        self.window.last_result = dict(algorithm=1, session=self.device.session,
                                      frame=6, pitch=-19.0, yaw=2.0)
        self.window.handle_event(p.Frame(event.message_id, event.flags, event.sequence,
                                        struct.pack('<15I', *fields)))
        text = self.window.flow_status.text()
        self.assertIn('第 3/4 步', text)
        self.assertIn('目标 ≤ -15°', text)
        self.assertIn('本步剩余 56 帧', text)
        self.assertIn('等待同帧结果', text)
        self.window.last_result['frame'] = 7
        self.window.update_business_progress()
        self.assertIn('Pitch -19.0°', self.window.flow_status.text())
        self.assertNotIn(p.NEXT_FRAME, [mid for mid, _ in self.device.commands])

    def test_recognition_requires_device_confirmation_and_supports_id_zero(self):
        self.window.begin_workflow('recognize')
        recorder = self.window.recorder
        self.settle()
        self.assertIsNotNone(self.window.workflow)
        self.window.advance_workflow({'matched': True, 'id': 0})
        self.window.advance_workflow({'matched': True, 'id': 0})
        self.assertIsNotNone(self.window.workflow)
        self.assertNotIn(p.NEXT_FRAME, [mid for mid, _ in self.device.commands])
        self.device.state = 0
        self.device.events.append(self.device.event(3, 2))
        self.settle()
        self.assertIsNone(self.window.workflow)
        self.assertTrue(recorder.complete)
        summary = json.loads((recorder.path / 'summary.json').read_text(encoding='utf-8'))
        self.assertEqual(summary['metadata']['outcome'], 'recognized')
        self.assertEqual(self.window.registry.item(0).text(), 'ID 0')
        self.assertIn('ID 0', self.window.flow_status.text())

    def test_recognition_terminal_duration_is_per_run_and_stays_frozen(self):
        cases = ((3, 0, '识别通过'), (7, 5, '活体未通过'), (4, 0, '执行超时'), (5, 0, '已取消'))
        with patch('tools.smart_door_lock_algo.gui.time') as clock:
            for algorithm in (p.ALGO_FACE, p.ALGO_PALM):
                self.window.algorithm_buttons.button(algorithm).setChecked(True)
                self.settle()
                for index, (outcome, status, reason) in enumerate(cases):
                    with self.subTest(algorithm=algorithm, outcome=outcome):
                        started = 100.0 * (algorithm * 10 + index)
                        clock.monotonic.return_value = started
                        self.window.begin_workflow('recognize')
                        self.settle()
                        clock.monotonic.return_value = started + 3.25
                        terminal = self.device.event(outcome, 2, status)
                        self.device.state = 0
                        self.window.handle_event(terminal)
                        self.settle()
                        text = self.window.flow_status.text()
                        self.assertIn(reason, text)
                        self.assertNotIn('识别耗时', text)
                        clock.monotonic.return_value = started + 100
                        self.window.handle_event(terminal)
                        self.assertEqual(self.window.flow_status.text(), text)

    def test_palm_image_registration_records_raw_image_and_terminal(self):
        self.window.algorithm_buttons.button(p.ALGO_PALM).setChecked(True)
        self.settle()
        pixels = bytes([97]) * (320 * 240)
        self.device.capabilities |= p.CAP_ALGORITHM_ROTATION
        self.window.begin_workflow('register', image=pixels, source='sample.bmp', image_orientation=0)
        recorder = self.window.recorder
        self.settle()
        uploaded = [data for mid, data in self.device.commands if mid == p.REGISTER_IMAGE]
        self.assertEqual(uploaded, [struct.pack('<HH', 320, 240) + pixels])
        session = self.device.session
        image = p.Frame(p.PALM_IMAGE, 2, 0, struct.pack('<5I', session, 1, 1, 320, 240) + pixels)
        result = p.Frame(p.PALM_RESULT, 2, 0, struct.pack('<IIIiiiifiIII', session, 1, 1, 1, 2, 30, 40, .9, 4, 128, 0, 0))
        self.window.handle_event(result)  # Test reverse arrival order too.
        self.window.handle_event(image)
        self.assertEqual(self.window.gray, pixels)
        self.device.state = 0
        self.device.events.append(self.device.event(6, 1))
        self.settle()
        self.assertTrue(recorder.complete)
        self.assertEqual(len(list(recorder.path.glob('*.bmp'))), 1)
        summary = json.loads((recorder.path / 'summary.json').read_text(encoding='utf-8'))
        self.assertEqual(summary['metadata']['source'], 'sample.bmp')
        self.assertEqual(summary['metadata']['outcome'], 'saved')
        self.assertIn('注册成功', self.window.flow_status.text())
        self.assertNotIn('识别耗时', self.window.flow_status.text())

    def test_cancel_and_old_terminal_do_not_affect_next_business(self):
        self.window.begin_workflow('recognize')
        recorder = self.window.recorder
        self.settle()
        old = self.device.event(3, 2)
        self.window.end_workflow()
        self.settle()
        self.assertIsNone(self.window.workflow)
        self.assertTrue(recorder.complete)
        self.window.begin_workflow('recognize')
        self.settle()
        self.window.handle_event(old)
        self.assertIsNotNone(self.window.workflow)
        self.assertIsNone(self.window.workflow.outcome)

    def test_normal_wall_clock_timeout_keeps_complete_record(self):
        self.window.begin_workflow('recognize')
        recorder = self.window.recorder
        self.settle()
        self.device.state = 0
        self.device.events.append(self.device.event(4, 0))
        self.settle()
        self.assertTrue(recorder.complete)
        summary = json.loads((recorder.path / 'summary.json').read_text(encoding='utf-8'))
        self.assertEqual(summary['metadata']['outcome'], 'timeout')

    def test_storage_failure_record_is_incomplete(self):
        self.device.capabilities |= p.CAP_ALGORITHM_ROTATION
        self.window.begin_workflow('register', image=bytes(320 * 240), source='bad.bmp', image_orientation=0)
        recorder = self.window.recorder
        self.settle()
        self.device.events.append(self.device.event(7, 1, 2))
        self.device.state = 0
        self.settle()
        self.assertFalse(recorder.complete)
        self.assertIn('存储', self.window.flow_status.text())







    def test_performance_statistics_are_removed_but_result_tabs_remain(self):
        self.assertEqual(self.window.bottom_tabs.count(), 1)
        self.assertEqual(self.window.bottom_tabs.tabText(0), '事件记录')
        self.assertIs(self.window.bottom_tabs.widget(0), self.window.log_group)
        self.assertFalse(hasattr(self.window, 'performance_table'))
        self.assertNotIn('business_timing', self.window.result_labels)
        self.assertNotIn('tuning_elapsed', self.window.result_labels)
        self.assertIn('brightness_sample', self.window.result_labels)

    def test_result_tabs_fill_gui_height_beside_shorter_event_log_area(self):
        self.assertIs(self.window.result_panel.parentWidget(), self.window.right_results_pane)
        self.assertIs(self.window.dual_group.parentWidget(), self.window.right_results_pane)
        self.assertEqual(self.window.right_results_pane.indexOf(self.window.result_panel), 0)
        self.assertEqual(self.window.right_results_pane.indexOf(self.window.dual_group), 1)
        self.assertEqual(self.window.right_results_pane.orientation(), QtCore.Qt.Horizontal)
        self.assertEqual(self.window.vertical.orientation(), QtCore.Qt.Vertical)
        self.assertEqual(self.window.vertical.indexOf(self.window.workspace), 0)
        self.assertEqual(self.window.vertical.indexOf(self.window.bottom_tabs), 1)
        self.assertIs(self.window.bottom_tabs.widget(1), self.window.log_group)
        self.assertEqual(self.window.main_splitter.orientation(), QtCore.Qt.Horizontal)
        self.assertEqual(self.window.main_splitter.indexOf(self.window.vertical), 0)
        self.assertEqual(self.window.main_splitter.indexOf(self.window.right_results_pane), 1)
        self.window.resize(1600, 900)
        self.window.show()
        self.app.processEvents()
        self.assertEqual(self.window.right_results_pane.height(), self.window.vertical.height())
        self.assertLessEqual(self.window.vertical.sizes()[1], 300)

    def test_unified_face_first_mode_hides_switcher_and_keeps_registry_and_params(self):
        offline = Workbench()
        try:
            self.assertTrue(offline.mode.isHidden())
            self.assertEqual(offline.algorithm, p.ALGO_BOTH)
            self.assertFalse(offline.dual_group.isHidden())
            self.assertEqual(offline.dual_group.title(), '人脸优先 + 掌静脉识别结果')
            self.assertFalse(offline.params.isHidden())
            self.assertFalse(offline.palm_params.isHidden())
            self.assertFalse(offline.business_params[p.ALGO_FACE].group.isHidden())
            self.assertFalse(offline.business_params[p.ALGO_PALM].group.isHidden())
            self.assertTrue(offline.register_button.isHidden())
            self.assertTrue(offline.upload.isHidden())
            self.assertFalse(offline.registry_target_widget.isHidden())
            self.assertFalse(offline.register_face_button.isHidden())
            self.assertFalse(offline.register_palm_button.isHidden())
            self.assertFalse(offline.register_face_image_button.isHidden())
            self.assertFalse(offline.register_palm_image_button.isHidden())
            self.assertFalse(offline.register_face_image_button.isEnabled())
            self.assertFalse(offline.register_palm_image_button.isEnabled())
        finally:
            offline.close()

        # Non-unified connected window hides the unified image buttons.
        self.assertTrue(self.window.register_face_image_button.isHidden())
        self.assertTrue(self.window.register_palm_image_button.isHidden())

        self.device.capabilities |= p.CAP_BIO_BOTH | p.CAP_BIO_FACE_FIRST_PALM | p.CAP_FACE_CONFIG_EXT2
        self.window.enable_controls()
        self.settle()
        self.assertTrue(self.window.mode.isHidden())
        self.assertEqual(self.window.algorithm, p.ALGO_BOTH)
        self.assertFalse(self.window.ext2_params.isHidden())
        self.assertFalse(self.window.palm_params.isHidden())
        self.assertTrue(self.window.register_face_button.isEnabled())
        self.assertTrue(self.window.register_palm_button.isEnabled())
        self.assertFalse(self.window.register_face_image_button.isHidden())
        self.assertFalse(self.window.register_palm_image_button.isHidden())
        self.assertFalse(self.window.register_face_image_button.isEnabled())
        self.assertFalse(self.window.register_palm_image_button.isEnabled())
        self.assertIn('不支持分片图片注册', self.window.register_face_image_button.toolTip())
        self.device.capabilities |= p.CAP_IMAGE_UPLOAD_CHUNKED
        self.window.enable_controls()
        self.settle()
        self.assertTrue(self.window.register_face_image_button.isEnabled())
        self.assertTrue(self.window.register_palm_image_button.isEnabled())
        self.assertNotIn('不支持分片图片注册', self.window.register_face_image_button.toolTip())
        self.assertTrue(self.window.query.isEnabled())

        self.device.commands.clear()
        self.window.registry_target_buttons.button(p.ALGO_PALM).setChecked(True)
        self.settle()
        self.assertEqual(
            [struct.unpack('<I', data)[0] for mid, data in self.device.commands if mid == p.BIO_REGISTRY],
            [p.ALGO_PALM])

        with patch.object(Q.QMessageBox, 'question', return_value=Q.QMessageBox.Yes):
            self.device.commands.clear()
            self.window.clear_registry()
            self.settle()
        self.assertEqual(
            [struct.unpack('<2I', data) for mid, data in self.device.commands if mid == p.BIO_DELETE],
            [(p.ALGO_PALM, 0xffffffff)])

        self.device.commands.clear()
        self.window.register_palm_button.click()
        self.settle()
        subs = [struct.unpack('<I', data)[0] for mid, data in self.device.commands if mid == p.SUBSCRIBE]
        self.assertTrue(subs and (subs[-1] & 3) == 3)
        begins = [struct.unpack_from('<2I', data) for mid, data in self.device.commands if mid == p.BIO_BEGIN]
        self.assertEqual(begins, [(p.ALGO_PALM, 1)])
        self.device.events.append(self.device.event(5))
        self.settle()

        self.device.commands.clear()
        self.window.register_face_button.click()
        self.settle()
        begins = [struct.unpack_from('<2I', data) for mid, data in self.device.commands if mid == p.BIO_BEGIN]
        self.assertEqual(begins, [(p.ALGO_FACE, 1)])

    def test_unified_face_and_palm_image_registration_uploads_chunks_and_renders_static_result(self):
        from PIL import Image
        from tools.smart_door_lock_algo.registration_image import prepare_image

        path = Path(self.temp.name) / 'enroll.png'
        source = Image.new('RGB', (320, 240), (70, 110, 150))
        source.save(path)
        self.device.capabilities |= (p.CAP_BIO_BOTH | p.CAP_BIO_FACE_FIRST_PALM |
                                     p.CAP_ALGORITHM_ROTATION | p.CAP_IMAGE_UPLOAD_CHUNKED |
                                     p.CAP_LIGHT)
        self.device.rotation = 270
        self.device.light_percent = 0
        self.window.light.setValue(0)
        self.window.enable_controls()
        self.settle()
        expected = prepare_image(source, 320, 240, 270)

        for button, algo, title, expect_live_hint, obj_label in (
            (self.window.register_face_image_button, p.ALGO_FACE, '人脸图片注册', True, '人脸'),
            (self.window.register_palm_image_button, p.ALGO_PALM, '掌静脉图片注册', False, '掌静脉'),
        ):
            with self.subTest(algorithm=algo):
                self.device.commands.clear()
                seen_dialogs = []
                def fake_exec(dialog):
                    labels = [w.text() for w in dialog.findChildren(Q.QLabel)]
                    seen_dialogs.append((dialog.windowTitle(), '\n'.join(labels)))
                    return Q.QDialog.Accepted
                with patch.object(Q.QFileDialog, 'getOpenFileName', return_value=(str(path), '')), \
                        patch.object(Q.QDialog, 'exec', fake_exec), \
                        patch.object(Q.QMessageBox, 'question') as confirm_ir:
                    button.click()
                    self.settle()
                confirm_ir.assert_not_called()
                self.assertEqual(len(seen_dialogs), 1)
                self.assertEqual(seen_dialogs[0][0], title)
                self.assertEqual('活体检查' in seen_dialogs[0][1], expect_live_hint)
                begins = [struct.unpack_from('<2I', data) for mid, data in self.device.commands if mid == p.BIO_BEGIN]
                self.assertEqual(begins, [(algo, 3)])
                self.assertFalse(any(mid == p.REGISTER_IMAGE for mid, _ in self.device.commands))
                chunks = [data for mid, data in self.device.commands if mid == p.REGISTER_IMAGE_CHUNK]
                self.assertEqual(len(chunks), 20)
                reassembled = bytearray()
                expected_offset = 0
                for chunk in chunks:
                    w, h, offset, total = p.IMAGE_CHUNK_HEADER.unpack_from(chunk, 0)
                    body = chunk[p.IMAGE_CHUNK_HEADER.size:]
                    self.assertEqual((w, h, offset, total), (320, 240, expected_offset, 320 * 240))
                    reassembled.extend(body)
                    expected_offset += len(body)
                self.assertEqual(bytes(reassembled), expected)

                frame_index = 1
                img_event_id = 0x202 if algo == p.ALGO_FACE else p.PALM_IMAGE
                img_payload = struct.pack('<5I', self.device.session, frame_index, 1, 320, 240) + expected
                if algo == p.ALGO_FACE:
                    res_payload = struct.pack('<IIIIiiiiffffiffIfIII',
                        self.device.session, frame_index, 1, 1, 10, 20, 60, 70, .9, 0., 0., 0.,
                        1, .95, .05, 0, .0, 0, 0, 0)
                    res_payload += struct.pack('<i5Ifi5I3fif',
                        1, 1, 1, 512, 1, 1, .95, 0, 0, 0, 0, 0, 0, .9, .9, .95, 1, .9)
                    res_event_id = p.FACE_RESULT
                else:
                    res_payload = struct.pack('<IIIiiiifiIII',
                        self.device.session, frame_index, 1, 10, 20, 60, 70, .91, -1, 128, 0, 0)
                    res_event_id = p.PALM_RESULT
                self.window.handle_event(p.Frame(img_event_id, 2, 0, img_payload))
                self.window.handle_event(p.Frame(res_event_id, 2, 0, res_payload))
                self.assertEqual(self.window.result_labels['mode'].text(), '静态输入 · 同帧结果')
                self.assertEqual(self.window.preview.object_label, obj_label)

                self.device.events.append(self.device.event(6, frame_index))
                self.device.state = 0
                self.settle()
                self.assertIsNone(self.window.workflow)

    def test_unified_image_registration_rejected_without_chunk_capability(self):
        self.device.capabilities |= p.CAP_BIO_BOTH | p.CAP_BIO_FACE_FIRST_PALM | p.CAP_ALGORITHM_ROTATION
        self.window.enable_controls()
        self.settle()
        self.device.commands.clear()
        with patch.object(Q.QFileDialog, 'getOpenFileName') as choose_image:
            self.window.register_image(target_algorithm=p.ALGO_FACE)
            self.settle()
            choose_image.assert_not_called()
        self.assertFalse(any(mid in (p.BIO_BEGIN, p.REGISTER_IMAGE, p.REGISTER_IMAGE_CHUNK)
                             for mid, _ in self.device.commands))
        self.assertIn('不支持该模式下的图片注册', self.window.log.toPlainText())

    def test_unified_continuous_face_first_streams_correlated_images_and_self_paces_business(self):
        self.device.capabilities |= p.CAP_BIO_BOTH | p.CAP_BIO_FACE_FIRST_PALM
        self.window.enable_controls()
        self.settle()

        self.device.commands.clear()
        self.window.start_algorithm_headless()
        self.settle()
        self.assertFalse(self.window.headless_algorithm)
        self.assertEqual(self.window.state, 2)
        subs = [struct.unpack('<I', data)[0] for mid, data in self.device.commands if mid == p.SUBSCRIBE]
        self.assertTrue(subs and (subs[-1] & 3) == 3)
        self.assertIn(p.CAMERA_START, [mid for mid, _ in self.device.commands])
        self.assertIn(p.START_ALGORITHM, [mid for mid, _ in self.device.commands])

        session = self.device.session
        gray = bytes(self.window.width * self.window.height)
        def image(frame):
            return p.Frame(0x202, 2, 0, struct.pack('<5I', session, frame, 0,
                             self.window.width, self.window.height) + gray)

        # Real firmware order: FACE_RESULT(has_face=True) -> EVT_IMAGE
        self.window.frame_requested = True
        self.window.handle_event(self.face_result_event(10, 0, has_face=True))
        self.assertTrue(self.window.frame_requested)
        self.window.handle_event(image(10))
        self.assertFalse(self.window.frame_requested)
        self.assertEqual(self.window.last_key, (session, 10, 0))
        self.assertEqual(self.window.result_labels['mode'].text(), '人脸优先 · 人脸')
        self.assertEqual(len(self.window._dual_overlay_boxes), 0)

        self.device.commands.clear()
        self.window.request_frame()
        self.settle()
        self.assertIn(p.NEXT_FRAME, [mid for mid, _ in self.device.commands])

        # Real firmware order: FACE_RESULT(has_face=False) -> PALM_RESULT -> EVT_IMAGE
        self.window.frame_requested = True
        self.window.handle_event(self.face_result_event(11, 0, has_face=False))
        self.assertTrue(self.window.frame_requested)
        palm_payload = struct.pack('<IIIiiiifiIII', session, 11, 1, 5, 6, 30, 40, .9, 0, 3, 1, 0)
        palm_payload += struct.pack('<II3fII2f', 1, 7, .91, .80, .11, 1, 2, .95, .88)
        self.window.handle_event(p.Frame(p.PALM_RESULT, 2, 0, palm_payload))
        self.assertTrue(self.window.frame_requested)
        self.window.handle_event(image(11))
        self.assertFalse(self.window.frame_requested)
        self.assertEqual(self.window.last_key, (session, 11, 0))
        self.assertEqual(self.window.result_labels['mode'].text(), '人脸优先 · 掌静脉')
        self.assertEqual(len(self.window._dual_overlay_boxes), 1)

        self.device.commands.clear()
        self.window.stop_algorithm()
        self.settle()
        mids = [mid for mid, _ in self.device.commands]
        self.assertIn(p.STOP_ALGORITHM, mids)
        self.assertIn(p.CAMERA_STOP, mids)
        self.assertEqual(self.window.state, 0)

        # Business BIO_BEGIN_BOTH under CAP_BIO_FACE_FIRST_PALM self-paces on device.
        self.device.commands.clear()
        self.window.begin_workflow('recognize')
        self.settle()
        self.device.commands.clear()
        self.window.request_frame()
        self.settle()
        self.assertNotIn(p.NEXT_FRAME, [mid for mid, _ in self.device.commands])

        session, request = self.device.session, self.device.request
        self.window.handle_event(p.Frame(p.BIO_WORKFLOW, 2, request, struct.pack(
            '<15I', session, request, 12, p.ALGO_FACE, 2, 3, 0, 12, 12, 1, 2, 0, 9, 0, 0)))
        self.assertIsNone(self.window.workflow)
        self.assertIn('识别通过 ID 9', self.window.flow_status.text())
        self.assertNotIn('另一路未确认', self.window.flow_status.text())

    def test_unified_palm_overlay_panel_sync_and_stale_cleanup(self):
        self.device.capabilities |= p.CAP_BIO_BOTH | p.CAP_BIO_FACE_FIRST_PALM | p.CAP_METERING_STATE
        self.connect_device()
        self.window.start_algorithm_headless()
        self.settle()

        session = self.device.session
        gray = bytes(self.window.width * self.window.height)
        def image(frame):
            return p.Frame(0x202, 2, 0, struct.pack('<5I', session, frame, 0,
                             self.window.width, self.window.height) + gray)

        # Frame 1: face detected -> populates live/pose/track and explicit '人脸' box label.
        self.window.handle_event(self.face_result_event(1, 0, has_face=True))
        self.window.handle_event(image(1))
        self.assertEqual(self.window.preview.object_label, '人脸')
        self.assertEqual(self.window.preview.face_box[3], '人脸')
        self.assertEqual(self.window.result_labels['live'].text(), '通过')
        self.assertIn('人脸 ', self.window.result_labels['scores'].text())

        # Frame 2: palm detected (no face) -> switches label, adds badged overlay, clears stale face fields.
        self.window.handle_event(self.face_result_event(2, 0, has_face=False))
        palm_payload = struct.pack('<IIIiiiifiIII', session, 2, 1, 5, 6, 30, 40, .91, 0, 128, 1, 0)
        palm_payload += struct.pack('<II3fII2f', 1, 7, .91, .80, .11, 1, 2, .95, .88)
        self.window.handle_event(p.Frame(p.PALM_RESULT, 2, 0, palm_payload))
        self.window.handle_event(image(2))
        self.assertEqual(self.window.preview.object_label, '掌静脉')
        self.assertIsNone(self.window.preview.face_box)
        self.assertEqual(len(self.window._dual_overlay_boxes), 1)
        box = self.window._dual_overlay_boxes[0]
        self.assertTrue(box[3].startswith('掌静脉 '))
        self.assertIs(box[4], True)
        self.assertEqual(self.window.result_labels['live'].text(), '不支持')
        self.assertEqual(self.window.result_labels['pose'].text(), '不支持')
        self.assertEqual(self.window.result_labels['track'].text(), '特征 128 维')
        self.assertIn('掌静脉检测 0.910', self.window.result_labels['scores'].text())
        self.assertIn('Top1 0.910', self.window.result_labels['palm_compare'].text())

        # LiveView.paintEvent must render both 5-tuple badged metering_boxes and 4-tuple face_box.
        self.window.preview.resize(320, 240)
        self.assertFalse(self.window.preview.grab().isNull())

        # Frame 3: neither target detected -> clears stale palm/face fields and overlay.
        self.window.handle_event(self.face_result_event(3, 0, has_face=False))
        no_palm = struct.pack('<IIIiiiifiIII', session, 3, 0, 0, 0, 0, 0, 0.0, 0, 0, 0, 0)
        self.window.handle_event(p.Frame(p.PALM_RESULT, 2, 0, no_palm))
        self.window.handle_event(image(3))
        self.assertEqual(self.window.result_labels['face'].text(), '未检测到人脸 / 手掌')
        self.assertEqual(self.window.result_labels['scores'].text(), '--')
        self.assertEqual(self.window.result_labels['live'].text(), '--')
        self.assertEqual(self.window.result_labels['pose'].text(), '--')
        self.assertEqual(self.window.result_labels['track'].text(), '--')
        self.assertEqual(self.window.result_labels['palm_compare'].text(), '--')
        self.assertEqual(self.window._dual_overlay_boxes, ())

        # Re-populate palm overlay, then verify _clear_metering_overlay() and show_frame(..., None) clear it.
        self.window.handle_event(self.face_result_event(4, 0, has_face=False))
        palm4 = struct.pack('<IIIiiiifiIII', session, 4, 1, 5, 6, 30, 40, .87, 0, 128, 1, 0)
        palm4 += struct.pack('<II3fII2f', 1, 7, .85, .50, .35, 1, 2, .95, .88)
        self.window.handle_event(p.Frame(p.PALM_RESULT, 2, 0, palm4))
        self.window.handle_event(image(4))
        self.assertEqual(len(self.window._dual_overlay_boxes), 1)
        self.window._clear_metering_overlay()
        self.assertEqual(self.window._dual_overlay_boxes, ())

        self.window.handle_event(self.face_result_event(5, 0, has_face=False))
        palm5 = struct.pack('<IIIiiiifiIII', session, 5, 1, 5, 6, 30, 40, .89, 0, 128, 1, 0)
        palm5 += struct.pack('<II3fII2f', 1, 7, .88, .50, .38, 1, 2, .95, .88)
        self.window.handle_event(p.Frame(p.PALM_RESULT, 2, 0, palm5))
        self.window.handle_event(image(5))
        self.assertEqual(len(self.window._dual_overlay_boxes), 1)
        self.window.show_frame((session, 6, 0), gray, None)
        self.assertEqual(self.window._dual_overlay_boxes, ())

        # Single-algo palm frame sets explicit '掌静脉' label; mode_changed(reset_frames=False) keeps it.
        palm_single = dict(algorithm=2, has_palm=1, x=10, y=20, w=60, h=80,
                           score=0.91, feature_count=128, compare_count=0)
        self.window.show_frame((session, 7, 0), gray, palm_single)
        self.assertEqual(self.window.preview.object_label, '掌静脉')
        self.assertEqual(self.window.preview.face_box[3], '掌静脉')
        self.assertFalse(self.window.preview.grab().isNull())
        self.window.mode_changed(query_registry=False, reset_frames=False)
        self.assertEqual(self.window.preview.object_label, '掌静脉')
        self.assertEqual(self.window.preview.face_box[3], '掌静脉')

        # Dual palm business recognition updates palm_compare, recognized, identity, and overlay color.
        self.window.stop_algorithm()
        self.settle()
        self.window.begin_workflow('recognize')
        self.settle()
        session, request = self.device.session, self.device.request
        self.window.handle_event(self.face_result_event(10, 0, has_face=False))
        palm10 = struct.pack('<IIIiiiifiIII', session, 10, 1, 8, 9, 40, 50, .93, 0, 128, 1, 0)
        palm10 += struct.pack('<II3fII2f', 1, 7, .92, .40, .52, 1, 2, .95, .90)
        self.window.handle_event(p.Frame(p.PALM_RESULT, 2, 0, palm10))
        self.window.handle_event(p.Frame(0x202, 2, 0, struct.pack(
            '<5I', session, 10, 0, self.window.width, self.window.height) + gray))
        self.assertEqual(len(self.window._dual_overlay_boxes), 1)
        biz = struct.pack('<15I', session, request, 10, p.ALGO_PALM, 2, 3, 0, 10, 10, 1, 2, 0, 7, 0, 0)
        biz += struct.pack('<IfI', 7, .92, 1)
        self.window.handle_event(p.Frame(p.BIO_WORKFLOW, 2, request, biz))
        self.assertEqual(self.window.result_labels['recognized'].text(), '已通过')
        self.assertEqual(self.window.result_labels['identity'].text(), '7')
        self.assertIn('Top1 0.920', self.window.result_labels['palm_compare'].text())
        self.assertEqual(self.window._dual_overlay_boxes[0][1].name(), '#80d6a7')

    def test_stop_button_cancels_active_workflow(self):
        self.connect_device()
        self.window.begin_workflow('recognize')
        self.settle()
        self.device.commands.clear()

        self.assertTrue(self.window.algorithm_stop.isEnabled())
        self.window.algorithm_stop.click()
        self.settle()

        mids = [mid for mid, _ in self.device.commands]
        self.assertIn(p.BIO_CANCEL, mids)
        self.assertIsNone(self.window.workflow)
        self.assertEqual(self.window.state, 0)

    def test_algorithm_start_confirms_and_sets_face_ir_before_start(self):
        self.device.capabilities |= p.CAP_LIGHT
        self.connect_device()
        self.window.light.setValue(0)
        self.device.commands.clear()
        with patch.object(self.window, 'submit', side_effect=lambda work, done: done(work())), \
                patch.object(Q.QMessageBox, 'question', return_value=Q.QMessageBox.Yes) as confirm:
            self.window.start_algorithm_headless()
            self.window.tick()
        confirm.assert_called_once()
        self.assertIn((face.IR, struct.pack('<I', 100)), self.device.commands)
        self.assertIn((p.START_ALGORITHM, b''), self.device.commands)
        self.assertLess(self.device.commands.index((face.IR, struct.pack('<I', 100))),
                        self.device.commands.index((p.START_ALGORITHM, b'')))
