"""Offscreen behavior tests; run with the GUI virtual environment."""
import importlib.util
import json
import os
from pathlib import Path
import struct
import tempfile
import threading
import types
import time
import unittest
from unittest.mock import patch
from tools.face_detect import protocol as p

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
HAS_QT = importlib.util.find_spec('PySide6') is not None
if HAS_QT:
    from PySide6 import QtWidgets as Q
    from tools.face_detect.cup2_gui.app import Window
    from tools.face_detect.cup2_gui.recorder import Recorder


class FakeClient:
    capabilities = p.CAP_SEPARATE_CAMERA | p.CAP_HOST_FLOW
    width, height = 320, 240
    error = None

    def __init__(self, *args):
        self.commands = []
        self.state = 0
        self.camera = False
        self.events = []
        self.closed = False

    def command(self, mid, data=b'', **kwargs):
        self.commands.append(mid)
        if mid == p.START:
            self.state = 2
        elif mid == p.STOP:
            self.state = 0
        elif mid == p.CAMERA_START:
            self.camera = True
        elif mid == p.CAMERA_STOP:
            self.camera = False
        elif mid == p.STATUS:
            return struct.pack('<5I', self.state, 1, 0, 0, 100)
        elif mid == p.CAMERA_STATUS:
            return struct.pack('<I', self.camera)
        elif mid == p.GET_CONFIG:
            return p.checked_config(p.DEFAULTS)
        elif mid == p.REGISTRY:
            return bytes(4)
        return b''

    def poll(self):
        if self.error:
            raise self.error
        frames, self.events = self.events, []
        return frames

    def close(self):
        self.closed = True


def raw_frame(frame=1):
    return p.Frame(p.PREVIEW_IMAGE, 2, 0,
                   struct.pack('<5I', 1, frame, 0, 320, 240) + bytes([127]) * (320 * 240))


@unittest.skipUnless(HAS_QT, 'requires PySide6 from cup2_gui/.venv')
class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Q.QApplication.instance() or Q.QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.window = Window()
        self.window.timer.stop()
        self.window.settings = type('Settings', (), {'setValue': lambda *a: None})()
        self.window.output.setText(self.temp.name)
        self.window.port.setCurrentText("mock")
        self.client = FakeClient()
        self.window.client = self.client
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.close()
        self.temp.cleanup()

    def settle(self):
        deadline = time.monotonic() + 3
        while self.window.pending and time.monotonic() < deadline:
            self.window.tick()
            self.app.processEvents()
            time.sleep(.005)
        self.assertIsNone(self.window.pending)

    def test_layout_preview_mode_does_not_send_commands(self):
        self.assertEqual(self.window.workspace.count(), 3)
        self.assertEqual(self.window.vertical.count(), 2)
        self.window.set_preview_mode(True)
        self.assertTrue(self.window.control_panel.isHidden())
        self.assertTrue(self.window.log_group.isHidden())
        self.assertTrue(self.window.registry_group.isHidden())
        self.assertFalse(self.window.result_panel.isHidden())
        self.window.set_preview_mode(False)
        self.assertFalse(self.window.control_panel.isHidden())
        self.assertFalse(self.window.log_group.isHidden())
        self.assertEqual(self.client.commands, [])

    def test_business_recognition_records_and_stops_after_two_matches(self):
        from tools.face_detect.tests.test_workflow import result
        self.window.speech.mute(True)
        self.window.begin_workflow('recognize')
        self.settle()
        recorder=self.window.recorder
        for index in (1,2):
            self.window.advance_workflow(result(index))
            self.window.frame_requested=False
            self.window.tick()
            self.settle()
        self.assertIsNone(self.window.workflow)
        self.assertIn(p.END,self.client.commands)
        self.assertTrue(recorder.complete)
        summary=json.loads((recorder.path/'summary.json').read_text(encoding='utf-8'))
        self.assertEqual(summary['metadata']['outcome'],'recognized')

    def test_colored_registration_results_are_visible_while_muted(self):
        self.window.speech.mute(True)
        for status, text, tone in ((0, '注册成功\nID 7', 'registered'),
                                    (6, '底库已满', 'warning'),
                                    (7, '执行超时', 'warning'),
                                    (9, '重复注册', 'warning')):
            self.window.handle_event(p.Frame(p.REGISTRATION, 2, 1,
                struct.pack('<5I', 1, status, 7, 1, 12)))
            card = self.window.notices.cards['register']
            self.assertEqual(card.message.text(), text)
            self.assertEqual(card.property('tone'), tone)
        self.window.clear_frames()
        self.assertEqual(card.message.text(), '重复注册')

    def test_guidance_updates_even_when_pose_warning_or_audio_busy(self):
        from tools.face_detect.cup2_gui.workflow import Workflow
        from tools.face_detect.tests.test_workflow import result
        self.window.workflow = Workflow('register')
        self.window.speech.mute(True)
        r = result(1, has_face=1, head_pose_filtered=1, feature_valid=0)
        self.window.show_frame((1,1,0), bytes(76800), r)
        self.assertEqual(self.window.notices.cards['register'].message.text(), '请向上转头')
        warning = self.window.notices.cards['abnormal']
        self.assertEqual(warning.message.text(), '请正视摄像头')
        self.assertEqual(warning.property('tone'), 'warning')
        self.window.advance_workflow(result(2, pitch=20))
        self.assertEqual(self.window.notices.cards['register'].message.text(), '请向左转头')

    def test_registration_stage_boundary_refreshes_pose_card_immediately(self):
        from tools.face_detect.cup2_gui.workflow import Workflow
        from tools.face_detect.tests.test_workflow import result
        self.window.workflow = Workflow('register')
        self.window.speech.mute(True)
        self.window.advance_workflow(result(1, pitch=20))
        self.assertEqual(self.window.workflow.stage, 1)
        self.assertEqual(self.window.notices.cards['register'].message.text(), '请向左转头')

    def test_green_notice_requires_business_confirmation_and_shows_id(self):
        from tools.face_detect.cup2_gui.workflow import Workflow
        from tools.face_detect.tests.test_workflow import result
        self.window.workflow = Workflow('recognize')
        self.window.speech.mute(True)
        card = self.window.notices.cards['recognize']
        self.window.advance_workflow(result(1, id=42))
        self.assertNotEqual(card.property('tone'), 'success')
        self.window.advance_workflow(result(2, id=42))
        self.assertEqual(card.property('tone'), 'success')
        self.assertEqual(card.message.text(), '识别通过\nID 42')
        self.window.finish_workflow()
        self.window.show_frame((1,3,0), bytes(76800), None)
        self.assertEqual(card.message.text(), '识别通过\nID 42')

    def test_red_notice_waits_for_fake_window_and_paints_background(self):
        from tools.face_detect.cup2_gui.workflow import Workflow
        from tools.face_detect.tests.test_workflow import result
        from PySide6.QtGui import QColor
        self.window.workflow = Workflow('recognize')
        self.window.speech.mute(True)
        card = self.window.notices.cards['fake']
        for i in range(1, 10):
            self.window.advance_workflow(result(i, is_live=0, feature_valid=0, live_filterd=1))
        self.assertNotEqual(card.property('tone'), 'danger')
        self.window.advance_workflow(result(10, is_live=0, feature_valid=0, live_filterd=1))
        self.assertEqual(card.message.text(), '非活体')
        self.app.processEvents()
        image = card.grab().toImage()
        ratio = image.devicePixelRatio()
        self.assertEqual(image.pixelColor(round(6*ratio),round(6*ratio)), QColor('#b63c40'))

    def test_notice_replaced_immediately_and_expires_after_three_seconds(self):
        from PySide6.QtTest import QTest
        card = self.window.notices.cards['abnormal']
        self.window.notices.show_notice('abnormal', '人脸过远', 'warning')
        self.window.notices.show_notice('abnormal', '人脸过近', 'warning')
        self.assertEqual(card.message.text(), '人脸过近')
        QTest.qWait(1150)
        self.assertEqual(card.message.text(), '人脸过近')
        self.assertEqual(card.property('tone'), 'warning')
        QTest.qWait(2200)
        self.assertEqual(card.message.text(), '暂无提示')
        self.assertEqual(card.property('tone'), 'idle')

    def test_new_workflow_clears_previous_colored_outcomes_in_preview_mode(self):
        self.window.notices.show_notice('fake', '非活体', 'danger')
        self.window.notices.show_notice('recognize', '识别通过\nID 9', 'success')
        self.window.set_preview_mode(True)
        self.assertTrue(self.window.notices.isVisible())
        self.window.speech.mute(True)
        self.window.begin_workflow('register')
        self.assertEqual(self.window.notices.cards['fake'].property('tone'), 'idle')
        self.assertEqual(self.window.notices.cards['recognize'].property('tone'), 'idle')
        self.settle()

    def test_registration_commit_contains_frame_and_track_token(self):
        from tools.face_detect.tests.test_workflow import result
        self.window.speech.mute(True)
        tokens=[]
        original=self.client.command
        def command(mid,data=b'',**kw):
            if mid==p.COMMIT_REGISTER:
                tokens.append(struct.unpack('<IIi',data))
                self.client.events.append(p.Frame(p.REGISTRATION,2,1,struct.pack('<5I',1,0,9,1,4)))
            return original(mid,data,**kw)
        self.client.command=command
        self.window.begin_workflow('register')
        self.settle()
        for index,angles in enumerate([dict(pitch=20),dict(yaw=20),dict(pitch=-20),dict(yaw=-20)],1):
            self.window.advance_workflow(result(index,**angles))
        self.window.tick(); self.settle()
        self.assertEqual(tokens,[(1,4,1)])
        self.assertIsNone(self.window.workflow)

    def test_preview_and_algorithm_are_independent(self):
        self.window.start_stream(False)
        self.settle()
        self.assertTrue(self.client.camera)
        self.assertEqual(self.client.state, 0)
        self.assertIsNone(self.window.recorder)
        self.client.events.append(raw_frame())
        self.window.tick()
        self.assertIsNotNone(self.window.preview.image)
        self.assertIn('算法关闭', self.window.result_labels['mode'].text())
        self.window.command(p.START)
        self.settle()
        self.window.command(p.STOP)
        self.settle()
        self.assertTrue(self.client.camera)
        self.assertEqual(self.client.commands.count(p.CAMERA_START), 1)
        self.assertNotIn(p.CAMERA_STOP, self.client.commands)
        self.window.stop_stream()
        self.settle()
        self.assertFalse(self.client.camera)
        self.assertEqual(list(Path(self.temp.name).iterdir()), [])

    def test_start_algorithm_background_frames_do_not_disable_recognition_button(self):
        entered = threading.Event()
        release = threading.Event()
        original = self.client.command

        def command(mid, payload=b'', **kw):
            if mid == p.NEXT_FRAME:
                entered.set()
                if not release.wait(3):
                    raise TimeoutError('test frame gate')
            return original(mid, payload, **kw)

        self.client.command = command
        self.client.camera = self.window.capturing = True
        self.window.command(p.START)
        try:
            deadline = time.monotonic() + 2
            while not entered.is_set() and time.monotonic() < deadline:
                self.window.tick()
                self.app.processEvents()
                time.sleep(.005)
            self.assertTrue(entered.is_set(), 'START did not initiate background frames')
            self.assertEqual(self.window.state, 2)
            for _ in range(3):
                self.window.tick()
                self.app.processEvents()
                self.assertTrue(self.window.recognize_button.isEnabled(),
                                'a background frame request disabled the recognition button')
                self.assertTrue(self.window.algorithm_stop.isEnabled())
                self.assertTrue(self.window.register_button.isEnabled())
        finally:
            release.set()

    def test_recognition_click_during_frame_request_is_queued_and_old_frame_not_counted(self):
        from tools.face_detect.tests.test_workflow import result
        entered = threading.Event()
        release = threading.Event()
        original = self.client.command

        def command(mid, payload=b'', **kw):
            if mid == p.NEXT_FRAME:
                entered.set()
                if not release.wait(3):
                    raise TimeoutError('test frame gate')
            return original(mid, payload, **kw)

        self.client.command = command
        self.client.state = self.window.state = 2
        self.client.camera = self.window.capturing = True
        self.window.speech.mute(True)
        self.window.enable_controls()
        self.window.request_frame()
        try:
            self.assertTrue(entered.wait(1))
            self.window.recognize_button.click()
            self.assertIsNotNone(self.window.workflow)
            self.assertIsNotNone(self.window.pending)
            self.assertFalse(self.window.recognize_button.isEnabled())  # Actual user operation.
            self.window.advance_workflow(result(1))  # The previous preview session's last frame.
            self.assertEqual(self.window.workflow.frame_cnt, 0)
        finally:
            release.set()
        self.settle()
        self.assertEqual(self.client.commands[:4], [p.NEXT_FRAME, p.STOP, p.SUBSCRIBE, p.CAMERA_START])
        self.assertFalse(self.window.workflow_preparing)

    def test_failed_background_frame_closes_session_without_disabling_reconnect(self):
        def command(*args, **kwargs):
            raise OSError('frame transfer failed')
        self.client.command = command
        self.window.request_frame()
        future = self.window.frame_pending[1]
        with self.assertRaisesRegex(OSError, 'frame transfer failed'):
            future.result(timeout=1)
        self.window.tick()
        self.assertIsNone(self.window.client)
        self.assertIsNone(self.window.frame_pending)
        self.assertTrue(self.client.closed)
        self.assertTrue(self.window.connect_button.isEnabled())

    def test_cancel_during_background_capture_ignores_late_result(self):
        from tools.face_detect.cup2_gui.workflow import Workflow
        from tools.face_detect.tests.test_workflow import result
        self.window.workflow = Workflow('recognize')
        self.window.end_workflow('cancelled')
        self.window.advance_workflow(result(1))
        self.assertEqual(self.window.workflow.frame_cnt, 0)
        self.assertEqual(self.window.notices.cards['recognize'].message.text(), '已取消')
        self.assertIsNone(self.window.business_action)
        self.settle()

    def test_recording_writes_images_and_events(self):
        self.window.start_stream(True)
        self.settle()
        recorder = self.window.recorder
        self.client.events.append(raw_frame())
        self.window.tick()
        self.window.stop_stream()
        self.settle()
        summary = json.loads((recorder.path / 'summary.json').read_text())
        self.assertTrue(summary['complete'])
        self.assertEqual(summary['frames'], 1)
        from PIL import Image
        with Image.open(recorder.path / '00000001-00000001-0.bmp') as image:
            self.assertEqual(image.format, 'BMP')
            self.assertEqual(image.size, (320, 240))
            self.assertEqual(image.convert('L').tobytes(), bytes([127]) * 76800)
        event = json.loads((recorder.path / 'events.jsonl').read_text())
        self.assertEqual(event['image'], '00000001-00000001-0.bmp')
        self.assertFalse(event['algorithm_processed'])
        self.assertIsNone(self.window.recorder)

    def test_results_require_matching_image_and_raw_clears_overlay(self):
        image = raw_frame()
        paired_image = p.Frame(p.IMAGE, 2, 0, image.payload)
        result = bytearray(152)
        struct.pack_into('<4I', result, 0, 1, 1, 0, 1)
        struct.pack_into('<4i', result, 16, 10, 20, 60, 80)
        self.window.handle_event(p.Frame(p.RESULT, 2, 0, bytes(result)))
        self.assertIsNone(self.window.preview.image)
        self.window.handle_event(paired_image)
        self.assertIn('同帧结果', self.window.result_labels['mode'].text())
        self.assertEqual(self.window.gray, bytes([127]) * 76800)
        self.assertEqual(self.window.preview.image.pixelColor(10, 20).red(), 127)
        self.assertIsNotNone(self.window.preview.face_box)
        saved = Path(self.temp.name) / 'raw.bmp'
        with patch.object(Q.QFileDialog, 'getSaveFileName', return_value=(str(saved), 'BMP')):
            self.window.save_image()
        from PIL import Image
        with Image.open(saved) as image:
            self.assertEqual(image.format, 'BMP')
            self.assertEqual(image.size, (320, 240))
            self.assertEqual(image.convert('L').tobytes(), bytes([127]) * 76800)
        self.window.handle_event(raw_frame(2))
        self.assertEqual(self.window.result_labels['face'].text(), '--')
        self.assertIsNone(self.window.preview.face_box)

    def test_failed_capture_marks_recording_incomplete(self):
        original = self.client.command
        def command(mid, data=b''):
            if mid == p.CAMERA_START:
                raise RuntimeError('camera unavailable')
            return original(mid, data)
        self.client.command = command
        self.window.start_stream(True)
        path = self.window.recorder.path
        self.settle()
        self.assertIsNone(self.window.recorder)
        self.assertFalse(json.loads((path / 'summary.json').read_text())['complete'])
        self.assertFalse(self.window.capturing)

    def test_detect_threshold_control_and_wire_value(self):
        self.assertEqual(len(self.window.fields), 10)
        box = self.window.fields[-1]
        self.assertEqual(box.objectName(), 'detectOutThreshold')
        self.assertEqual(box.minimum(), 0.0)
        self.assertEqual(box.maximum(), 1.0)
        self.assertEqual(box.value(), 0.5)
        self.assertIn('PARAM_DETECT_OUT_THRES', box.toolTip())
        self.assertIn('PARAM_DETECT_PROTHRES', box.toolTip())
        self.assertAlmostEqual(struct.unpack_from('<f', p.checked_config(p.DEFAULTS), 36)[0], .5, places=6)
        box.setValue(.2)
        self.window.command(p.DEFAULT_CONFIG)
        self.settle()
        self.assertAlmostEqual(box.value(), .5, places=6)

    def test_save_config_keeps_preview_and_recording_active(self):
        for record in (False, True):
            self.window.start_stream(record)
            self.settle()
            recorder = self.window.recorder
            self.assertTrue(self.window.params.isEnabled())
            self.window.command(p.SET_CONFIG, p.checked_config(p.DEFAULTS))
            self.settle()
            self.assertTrue(self.client.camera)
            self.assertIs(self.window.recorder, recorder)
            self.assertNotIn(p.CAMERA_STOP, self.client.commands)
            self.window.command(p.START)
            self.settle()
            self.assertFalse(self.window.params.isEnabled())
            self.window.command(p.STOP)
            self.settle()
            self.assertTrue(self.window.params.isEnabled())
            self.window.stop_stream()
            self.settle()
            self.client.commands.clear()

    def test_unsupported_firmware_rejected_without_camera_start(self):
        self.window.client = None
        old = FakeClient()
        old.capabilities = 0
        with patch('tools.face_detect.cup2_gui.app.Client', return_value=old):
            self.window.connect()
            self.settle()
        self.assertTrue(old.closed)
        self.assertIsNone(self.window.client)
        self.assertNotIn(p.CAMERA_START, old.commands)

    def test_cancel_silent_connection_then_reconnect(self):
        self.window.client = None
        entered = threading.Event()
        def silent(port, *, handshake_timeout, cancel_event):
            self.assertEqual(handshake_timeout, 3)
            entered.set()
            cancel_event.wait(2)
            raise InterruptedError('已取消连接')
        with patch('tools.face_detect.cup2_gui.app.Client', side_effect=silent):
            self.window.connect()
            self.assertTrue(entered.wait(1))
            self.assertTrue(self.window.disconnect_button.isEnabled())
            self.assertEqual(self.window.disconnect_button.text(), '取消连接')
            self.window.disconnect()
            self.settle()
        self.assertTrue(self.window.connect_button.isEnabled())
        self.assertTrue(self.window.port.isEnabled())
        self.assertFalse(self.window.connecting)
        self.assertIsNone(self.window.client)
        new = FakeClient()
        with patch('tools.face_detect.cup2_gui.app.Client', return_value=new):
            self.window.connect()
            self.settle()
        self.assertIs(self.window.client, new)
        self.assertTrue(self.window.preview_button.isEnabled())

    def test_recognized_flash_port_rejected_before_open(self):
        self.window.client = None
        port = types.SimpleNamespace(device='mock', vid=0x1a86, pid=0x55d3, description='USB Single Serial')
        with patch('serial.tools.list_ports.comports', return_value=[port]):
            with patch('tools.face_detect.cup2_gui.app.Client') as client:
                self.window.connect()
                client.assert_not_called()
        self.assertIsNone(self.window.pending)
        self.assertIn('烧录', self.window.port_hint.text())

    def test_close_window_cancels_pending_handshake(self):
        self.window.client = None
        entered = threading.Event()
        def silent(port, *, handshake_timeout, cancel_event):
            entered.set()
            cancel_event.wait(2)
            raise InterruptedError('已取消连接')
        with patch('tools.face_detect.cup2_gui.app.Client', side_effect=silent):
            self.window.connect()
            self.assertTrue(entered.wait(1))
            start = time.monotonic()
            self.window.close()
            self.assertLess(time.monotonic() - start, .5)

    def test_registry_list_preserves_selection_and_deletes_selected_id(self):
        ids = [11, 27, 42]
        original = self.client.command
        deleted = []
        def command(mid, data=b'', **kwargs):
            if mid == p.REGISTRY:
                return struct.pack('<' + 'I' * (len(ids) + 1), len(ids), *ids)
            if mid == p.DELETE:
                ident = struct.unpack('<I', data)[0]
                deleted.append(ident)
                ids.remove(ident)
                return b''
            return original(mid, data, **kwargs)
        self.client.command = command
        self.window.command(p.REGISTRY)
        self.settle()
        self.assertIsInstance(self.window.registry, Q.QListWidget)
        self.assertEqual(self.window.registry.count(), 3)
        self.window.registry.setCurrentRow(1)
        self.window.command(p.REGISTRY)
        self.settle()
        self.assertEqual(self.window.selected_face_id(), 27)
        self.window.delete_selected_face()
        self.settle()
        self.assertEqual(deleted, [27])
        self.assertEqual(self.window.registry.count(), 2)
        self.assertEqual(self.window.selected_face_id(), 11)

    def test_delete_and_clear_keep_preview_and_recording_active(self):
        original = self.client.command
        ids = [11, 27]
        def command(mid, data=b'', **kwargs):
            if mid == p.REGISTRY:
                return struct.pack('<' + 'I' * (len(ids) + 1), len(ids), *ids)
            if mid == p.DELETE:
                ident = struct.unpack('<I', data)[0]
                ids.clear() if ident == 0xffffffff else ids.remove(ident)
                return b''
            return original(mid, data, **kwargs)
        self.client.command = command
        for record in (False, True):
            ids[:] = [11, 27]
            self.window.command(p.REGISTRY)
            self.settle()
            self.window.start_stream(record)
            self.settle()
            recorder = self.window.recorder
            self.assertTrue(self.window.delete.isEnabled())
            self.assertTrue(self.window.clear.isEnabled())
            self.window.command(p.START)
            self.settle()
            self.assertFalse(self.window.delete.isEnabled())
            self.assertFalse(self.window.clear.isEnabled())
            self.window.command(p.STOP)
            self.settle()
            self.window.delete.click()
            self.settle()
            self.assertEqual(ids, [27])
            with patch.object(Q.QMessageBox, 'question', return_value=Q.QMessageBox.Yes):
                self.window.clear.click()
            self.settle()
            self.assertEqual(self.window.registry.count(), 0)
            self.assertTrue(self.client.camera)
            self.assertIs(self.window.recorder, recorder)
            self.assertNotIn(p.CAMERA_STOP, self.client.commands)
            self.client.events.append(raw_frame())
            self.window.tick()
            self.assertIsNotNone(self.window.preview.image)
            self.window.stop_stream()
            self.settle()
            if recorder:
                self.assertTrue(recorder.complete)
                self.assertEqual(recorder.frames, 1)
            self.client.commands.clear()

    def test_face_box_is_sharp_with_smooth_scaling_and_letterboxing(self):
        from PySide6 import QtCore, QtGui
        from tools.face_detect.cup2_gui.app import LiveView
        view = LiveView()
        gray = bytes([127]) * 76800
        view.image = QtGui.QImage(gray, 320, 240, 320, QtGui.QImage.Format_Grayscale8).copy()
        color = QtGui.QColor('#ffcc66')
        view.face_box = (QtCore.QRectF(10, 20, 60, 80), color, 0.923)
        view.resize(640, 600)  # Image is 640x480, vertically centered at y=60.
        view.show()
        self.app.processEvents()
        try:
            for smooth in (False, True):
                view.smooth = smooth
                view.update()
                image = view.grab().toImage()
                ratio = image.devicePixelRatio()
                pixel = lambda x, y: image.pixelColor(round(x * ratio), round(y * ratio))
                self.assertEqual(pixel(20, 110), color)
                self.assertEqual(pixel(25, 110), QtGui.QColor(127, 127, 127))
                self.assertEqual(pixel(20, 20), QtGui.QColor('#080d11'))
        finally:
            view.close()

    def test_face_score_prefers_above_and_falls_back_below_image_edge(self):
        from PySide6 import QtCore, QtGui
        from tools.face_detect.cup2_gui.app import LiveView
        view = LiveView()
        gray = bytes([127]) * 76800
        view.image = QtGui.QImage(gray, 320, 240, 320, QtGui.QImage.Format_Grayscale8).copy()
        view.resize(640, 600)  # Camera starts at y=60, below the letterbox.
        view.show()
        self.app.processEvents()
        try:
            for top, label_y in ((60, 173), (0, 227)):
                # Above a box at y=180; below a box spanning y=60..220.
                view.face_box = (QtCore.QRectF(10, top, 60, 80),
                                 QtGui.QColor('#ffcc66'), 0.923)
                image = view.grab().toImage()
                ratio = image.devicePixelRatio()
                pixel = lambda x, y: image.pixelColor(round(x * ratio), round(y * ratio))
                self.assertEqual(pixel(21, label_y), QtGui.QColor('#080d11'))
                # Label contains foreground text, not just its dark background.
                height = view.fontMetrics().height() + 8
                start = 176 - height if top else 224
                colors = {pixel(x, y).name() for x in range(24, 100)
                          for y in range(start + 4, start + height - 4)}
                self.assertGreaterEqual(len(colors), 2)  # Non-antialiased fonts have exactly foreground/background.
                view.face_box = None
                image = view.grab().toImage()
                self.assertEqual(pixel(21, label_y), QtGui.QColor(127, 127, 127))
        finally:
            view.close()
