"""Door-lock workbench sharing the CUP2 layout; business rules run on device."""
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import os
import json
import struct
import sys
import threading
import time
from PySide6 import QtCore, QtGui, QtWidgets as Q
from tools.face_detect import protocol as face
from tools.face_detect.cup2_gui.app import Window, NoWheelSpinBox, NoWheelDoubleSpinBox
from tools.face_detect.cup2_gui.recorder import Recorder
from .client import Client
from . import protocol as p
from .camera_presets import CameraPreset, PresetStore, MODEL_GC0328, exposure_limit, scale_exposure
from .manual_exposure import ManualExposureSession

class AlgorithmReadoutOverlay(Q.QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('algorithmReadoutOverlay')
        self._drag_offset = None
        self.closed_by_user = False
        layout = Q.QVBoxLayout(self)
        layout.setContentsMargins(16, 10, 8, 12)
        header = Q.QHBoxLayout()
        header.addWidget(Q.QLabel('算法实时关键数据'))
        header.addStretch(1)
        close = Q.QPushButton('×')
        close.setFixedSize(32, 32)
        close.setToolTip('关闭浮窗')
        close.clicked.connect(self._close_overlay)
        header.addWidget(close)
        layout.addLayout(header)
        self.text_label = Q.QLabel()
        self.text_label.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        self.text_label.setTextFormat(QtCore.Qt.PlainText)
        layout.addWidget(self.text_label)

    def _close_overlay(self):
        self.closed_by_user = True
        self.hide()

    def set_readout(self, text):
        self.text_label.setText(text)

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            self._drag_offset = event.position().toPoint()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and event.buttons() & QtCore.Qt.LeftButton:
            self.move(self.pos() + event.position().toPoint() - self._drag_offset)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_offset = None
        super().mouseReleaseEvent(event)


class NoWheelComboBox(Q.QComboBox):
    def wheelEvent(self, event):
        event.ignore()


class HexSpinBox(NoWheelSpinBox):
    def textFromValue(self, value):
        return f'0x{value:02X}'

    def validate(self, text, position):
        stripped = text.strip()
        if stripped.lower().startswith('0x'):
            digits = stripped[2:]
            if not digits:
                return QtGui.QValidator.Intermediate, text, position
            try:
                value = int(digits, 16)
            except ValueError:
                return QtGui.QValidator.Invalid, text, position
            state = (QtGui.QValidator.Acceptable
                     if self.minimum() <= value <= self.maximum()
                     else QtGui.QValidator.Invalid)
            return state, text, position
        return super().validate(text, position)

    def valueFromText(self, text):
        try:
            return int(text.strip(), 0)
        except ValueError:
            return self.value()


BRIGHTNESS_FIELDS = (
    ('brightness_sample', '亮度采样'),
    ('brightness_face', '人脸均值'),
    ('brightness_background', '背景均值'),
    ('brightness_sides', '左右脸均值'),
    ('brightness_palm', '手掌均值'),
    ('brightness_frame', '全图均值'),
    ('brightness_roi', 'ROI 均值'),
    ('brightness_ratios', '高光 / 暗部'),
)


class Workbench(Window):
    settings_application = 'SmartDoorLockWorkbench'
    default_face_config = p.DEFAULT_FACE_CONFIG
    default_max_frames = p.BusinessPolicy().max_frames
    _io_ready = QtCore.Signal(object)

    def __init__(self):
        self._closing = False
        self._in_tick = False
        self._io_tick_pending = False
        self.camera_control_widgets = {}
        self.camera_control_runtime = {}
        self.camera_control_defaults = {}
        self.camera_control_group = None
        self.camera_reg_group = None
        self.camera_reg_caps = None
        self.camera_reg_widgets = {}
        self.camera_raw_widgets = {}
        self.camera_raw_overrides = set()
        self.camera_preset_group = None
        self.tuning_profile_group = None
        self.tuning_profile_values = []
        self.camera_preset_select = None
        self.camera_preset_widgets = {}
        self.image_tuning_group = None
        self.image_tuning_enabled = True
        self.image_tuning_default_enabled = True
        self.manual_exposure = None
        self.manual_exposure_group = None
        self.manual_gain_registers = {}
        self._manual_exposure_values = {}
        self._manual_exposure_state = None
        self.camera_presets = []
        self.camera_preset_store = None
        self.camera_timing_caps = None
        self.last_business_request = 0
        self.active_business_request = None
        self.last_business = None
        self.dual_active_lanes = 0
        self.dual_waiting_lanes = 0
        self.dual_frame_results = {}
        self.dual_business_results = {}
        self.dual_lane_business = {}
        self.dual_lane_results = {}
        self.dual_released = set()
        self.dual_last_frame = None
        self._dual_overlay_boxes = ()
        self.dual_cards = {}
        self.last_result = None
        self.face_details_result = None
        self._capability_client = None
        self._algorithm_capabilities = 0
        self.scene_enabled = True
        self.scene_frames = {}
        self.tuning_frames = {}
        self.scene_key = None
        self.palm_confirmation = None
        self.palm_area_applied = None
        self.record_source = None
        self.recog_block_applied = None
        self.ext2_applied = None
        self.rotation_applied = None
        self.headless_algorithm = False
        self._face_first_camera_owner = False
        self.metering_state = None
        self.metering_revision = None
        self.metering_checked_values_revision = None
        self.metering_last_read = 0.0
        self.metering_read_pending = False
        self.metering_overlay = True
        self.measure_window_enabled = None
        self.measure_window_change_pending = False
        super().__init__()
        self._dock_results_full_height()
        # Readers and executor callbacks may run outside Qt's main thread.
        # Keep the inherited 30 ms timer for timeout/status maintenance, but
        # deliver accepted data/completions without waiting for its next tick.
        # Older PySide6 versions otherwise call our serial-port connect() method.
        QtCore.QObject.connect(self, QtCore.SIGNAL('_io_ready(PyObject)'),
                               self._schedule_io_tick, QtCore.Qt.QueuedConnection)
        self.setWindowTitle('Smart Door Lock — CUP2 工作台')
        self.output.setText(self.settings.value('output', './door-lock-captures'))
        preset_path = self.settings.value(
            'camera_preset_path', str(Path.home() / '.smart-door-lock' / 'camera-presets.json'))
        self.camera_preset_store = PresetStore(preset_path)
        try:
            self.camera_presets = self.camera_preset_store.load()
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            self.camera_presets = [CameraPreset('GC0328 默认')]
            self.log_event(f'摄像头预设读取失败，已使用默认值：{exc}')
        self._refresh_camera_preset_list(0)
        self.header.findChild(Q.QLabel, 'title').setText('CUP2  /  SMART DOOR LOCK')
        self.preview.empty_text = '等待摄像头画面\n点击“预览”或“采集”'
        self.statusBar().showMessage('预览不保存；采集保存图像、结果和事件。算法独立启停。')
        self._compact_preview_toolbar()
        self._setup_metering_ui()
        self._setup_algorithm_overlay()
        # The register controls add several rows to the shared left panel.
        # Keep enough width for labels and the hex editors at the default size.
        # The camera tab's fixed register rows need roughly 430px before the
        # form starts clipping. Keep that as the stable sidebar baseline.
        self.control_panel.setMinimumWidth(440)
        self.control_panel.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.control_panel.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.workspace.setSizes([440, 650])
        self.vertical.setStretchFactor(0, 1)
        self.vertical.setStretchFactor(1, 0)
        QtCore.QTimer.singleShot(0, self._fit_vertical_workspace)
        self.mode_changed()
        # The base workbench's button only sends START. For this app, make
        # that action start the camera input as well, without enabling preview.
        self.algorithm_start.clicked.disconnect()
        self.algorithm_start.clicked.connect(self.start_algorithm_headless)

    def _setup_algorithm_overlay(self):
        # Large, independent readout for wall-screen viewing. Existing result
        # panel widgets remain unchanged.
        self.algorithm_overlay = AlgorithmReadoutOverlay(self.preview.parentWidget())
        self.algorithm_overlay.setObjectName('algorithmReadoutOverlay')
        self.algorithm_overlay.setStyleSheet(
            'QFrame#algorithmReadoutOverlay { background: rgba(0, 0, 0, 220); '
            'color: #ffffff; border: 3px solid #00d4ff; border-radius: 10px; } '
            'QFrame#algorithmReadoutOverlay QLabel { color: #ffffff; font-size: 24pt; font-weight: 700; } '
            'QFrame#algorithmReadoutOverlay QPushButton { color: #ffffff; background: #284c5b; '
            'font-size: 20pt; font-weight: 700; border: 1px solid #7edfff; border-radius: 4px; }')
        self.algorithm_overlay.setVisible(False)
        self.algorithm_overlay.raise_()
        self.algorithm_overlay_timer = QtCore.QTimer(self)
        self.algorithm_overlay_timer.timeout.connect(self._refresh_algorithm_overlay)
        self.algorithm_overlay_timer.start(200)
        self.exposure_read_timer = QtCore.QTimer(self)
        self.exposure_poll_future = None
        self.exposure_read_timer.timeout.connect(self._poll_actual_exposure)
        self.exposure_read_timer.start(100)
        self._position_algorithm_overlay()

    def _poll_actual_exposure(self):
        if (not self.client or self.workflow or getattr(self, 'state', 0) != 2
                or not self.client.capabilities & p.CAP_CAMERA_CONTROLS):
            return
        if self.exposure_poll_future is not None:
            if not self.exposure_poll_future.done():
                return
            try:
                value = self.exposure_poll_future.result()
                if value is not None:
                    self.camera_actual_exposure.setText(f'{value} 行')
            except Exception:
                pass
            self.exposure_poll_future = None
        client = self.client
        self.exposure_poll_future = self.pool.submit(
            lambda: __import__('tools.smart_door_lock_algo.camera_presets', fromlist=['read_actual_exposure'])
            .read_actual_exposure(client))

    def _position_algorithm_overlay(self):
        if not hasattr(self, 'algorithm_overlay'):
            return
        host = self.preview.parentWidget()
        width = min(760, max(420, host.width() - 32))
        height = 190
        self.algorithm_overlay.setGeometry(16, max(0, host.height() - height - 16), width, height)
        self.algorithm_overlay.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_algorithm_overlay()

    def _refresh_algorithm_overlay(self):
        if not hasattr(self, 'algorithm_overlay'):
            return
        active = bool(getattr(self, 'state', 0) or getattr(self, 'stream_mode', None) == 'algorithm')
        self.algorithm_overlay.setVisible(active and not self.algorithm_overlay.closed_by_user)
        if not active or self.algorithm_overlay.closed_by_user:
            return
        labels = getattr(self, 'result_labels', {})
        def value(key):
            label = labels.get(key)
            return label.text().replace('\n', ' ') if label else '--'
        palm_mean = value("brightness_palm")
        if palm_mean != "—" and palm_mean != "--":
            measurement = f'手掌均值：{palm_mean}'
        else:
            measurement = (f'人脸均值：{value("brightness_face")}    背景均值：{value("brightness_background")}\n'
                          f'左右脸均值：{value("brightness_sides")}')
        self.algorithm_overlay.set_readout(
            f'活体：{value("live")}\n{measurement}\n'
            f'曝光时间：{getattr(self, "camera_actual_exposure", None).text() if getattr(self, "camera_actual_exposure", None) else "--"} 行')

    def _dock_results_full_height(self):
        self.bottom_tabs = Q.QTabWidget()
        self.bottom_tabs.setObjectName('eventTabs')
        self.bottom_tabs.addTab(self.log_group, '事件记录')
        self.vertical.insertWidget(1, self.bottom_tabs)
        self.bottom_tabs.setMinimumHeight(180)
        self.bottom_tabs.setMaximumHeight(300)

        content = self.result_panel.takeWidget()
        content.layout().removeWidget(self.dual_group)
        self.dual_group.setParent(None)
        self.result_panel.setWidget(content)

        self.right_results_pane = Q.QSplitter(QtCore.Qt.Horizontal)
        self.right_results_pane.setObjectName('rightResultsColumns')
        self.right_results_pane.setChildrenCollapsible(False)
        self.right_results_pane.setMinimumWidth(480)
        self.result_panel.setMinimumWidth(220)
        self.dual_group.setMinimumWidth(220)
        self.right_results_pane.addWidget(self.result_panel)
        self.right_results_pane.addWidget(self.dual_group)
        self.right_results_pane.setStretchFactor(0, 1)
        self.right_results_pane.setStretchFactor(1, 1)
        self.right_results_pane.setSizes([1, 1])

        root_layout = self.centralWidget().layout()
        root_layout.removeWidget(self.vertical)
        self.main_splitter = Q.QSplitter(QtCore.Qt.Horizontal)
        self.main_splitter.setObjectName('mainWorkspaceAndResults')
        self.main_splitter.setChildrenCollapsible(False)
        root_layout.addWidget(self.main_splitter, 1)
        self.main_splitter.addWidget(self.vertical)
        self.main_splitter.addWidget(self.right_results_pane)
        self.main_splitter.setStretchFactor(0, 1)
        self.main_splitter.setStretchFactor(1, 0)


    def _face_first_unified(self):
        return self.client is None or bool(self.client.capabilities & p.CAP_BIO_FACE_FIRST_PALM)

    def _palm_first_unified(self):
        return bool(self.client and self.client.capabilities & p.CAP_BIO_PALM_FIRST_FACE)

    def _face_first_continuous(self):
        return self._face_first_unified() and self.state == 2 and not self.workflow

    def _registry_algorithm(self):
        if self._face_first_unified() and hasattr(self, 'registry_target_buttons'):
            checked = self.registry_target_buttons.checkedId()
            if checked in (p.ALGO_FACE, p.ALGO_PALM):
                return checked
        return self.algorithm

    def _expected_dual_lanes(self, session, frame):
        if self._palm_first_unified():
            palm_result = self.dual_frame_results.get((session, frame, p.ALGO_PALM))
            if palm_result is not None:
                return p.ALGO_PALM if palm_result.get('has_palm') else (p.ALGO_FACE | p.ALGO_PALM)
            return p.ALGO_FACE | p.ALGO_PALM
        if self.client and self.client.capabilities & p.CAP_BIO_FACE_FIRST_PALM:
            face_result = self.dual_frame_results.get((session, frame, p.ALGO_FACE))
            if face_result is not None:
                return p.ALGO_FACE if face_result.get('has_face') else (p.ALGO_FACE | p.ALGO_PALM)
            return p.ALGO_FACE | p.ALGO_PALM
        return self.dual_active_lanes

    def _reset_algorithm_metrics(self):
        self.algorithm_result_count = 0
        self.algorithm_rate_start = time.monotonic()
        self.algorithm_last_result_at = 0.0
        self.algorithm_rtt_total = 0.0
        self.algorithm_rtt_count = 0
        self.algorithm_rate_fps = 0.0
        self.algorithm_rtt_ms = 0.0
        self.rate_info.setText('算法结果 0.0 帧/秒 · 等待结果')

    def start_algorithm_headless(self):
        if not self.client or self.pending or self.state != 0:
            return
        if not self._selected_algorithm_supported():
            return
        if self._face_first_unified():
            if not self._ensure_algorithm_ir(lambda: self.start_algorithm_headless()):
                return
            self.headless_algorithm = False
            self._reset_algorithm_metrics()
            self.clear_frames()
            if self.stream_mode in ('preview', 'record'):
                self._face_first_camera_owner = False
                self.command(p.SUBSCRIBE, struct.pack('<I', self.scene_subscription(self.client.capabilities, 3)),
                             after=self._headless_camera_started)
                return
            self._face_first_camera_owner = True
            self.stream_mode = 'algorithm'
            self.log_event(('启动掌静脉优先 + 人脸连续识别（同步传输正在识别的图像）'
                            if self._palm_first_unified()
                            else '启动人脸优先 + 掌静脉连续识别（同步传输正在识别的图像）'))
            self.command(p.SUBSCRIBE, struct.pack('<I', self.scene_subscription(self.client.capabilities, 3)),
                         after=lambda: self.command(p.CAMERA_START,
                         after=self._headless_camera_started))
            return
        if not self._ensure_algorithm_ir(lambda: self.start_algorithm_headless()):
            return
        # An explicit preview/recording session remains active when algorithms
        # start. Only use results-only subscriptions when no image was requested.
        if self.stream_mode in ('preview', 'record'):
            self.headless_algorithm = False
            self.command(p.SUBSCRIBE, struct.pack('<I', self.scene_subscription(self.client.capabilities, 3)),
                         after=self._headless_camera_started)
            return
        self.headless_algorithm = True
        self.stream_mode = 'algorithm'
        self._reset_algorithm_metrics()
        self.clear_frames()
        self.log_event('启动算法（后台处理，不显示预览）')
        # Subscription bit 2 is algorithm results; omit bit 1 so the CP does
        # not packetize/send 640x480 images when no preview is requested.
        self.command(p.SUBSCRIBE, struct.pack('<I', self.scene_subscription(self.client.capabilities, 2)),
                     after=lambda: self.command(p.CAMERA_START,
                     after=self._headless_camera_started))

    def _headless_camera_started(self):
        # Queue the next command for the normal GUI transaction pump. This
        # avoids issuing START while CAMERA_START's completion callback still
        # owns the pending transaction.
        self.business_action = lambda: self.command(p.START_ALGORITHM)

    def _finish_headless_algorithm(self):
        was_headless = self.headless_algorithm
        self.headless_algorithm = False
        self._face_first_camera_owner = False
        self.stream_mode = None

    def stop_algorithm(self):
        if self.workflow:
            return super().stop_algorithm()
        if not self.headless_algorithm and not (self._face_first_unified() and self._face_first_camera_owner):
            return super().stop_algorithm()
        self.command(p.STOP_ALGORITHM, after=lambda: self._queue_headless_camera_stop())

    def _queue_headless_camera_stop(self):
        self.business_action = lambda: self.command(p.CAMERA_STOP,
                                                     after=self._finish_headless_algorithm)

    def _record_headless_result(self):
        self.frame_requested = False

    @QtCore.Slot(object)
    def _schedule_io_tick(self, client):
        if self._closing or (client is not None and client is not self.client):
            return
        if not self._io_tick_pending:
            self._io_tick_pending = True
            QtCore.QTimer.singleShot(0, self._run_io_tick)

    @QtCore.Slot()
    def _run_io_tick(self):
        self._io_tick_pending = False
        if not self._closing:
            self.tick()

    def tick(self):
        if self._closing or self._in_tick:
            return
        self._in_tick = True
        try:
            super().tick()
        finally:
            self._in_tick = False
        if hasattr(self, 'algorithm_rotation'):
            ready = bool(self.client and not self.pending and self.state in (0, 2) and not self.workflow and
                         self.client.capabilities & p.CAP_ALGORITHM_ROTATION)
            self.algorithm_rotation.setEnabled(ready)
        self._metering_tick()

    def _setup_metering_ui(self):
        """Create telemetry controls independently of the preset editor."""
        self.metering_group = Q.QGroupBox('当前测光窗口（设备状态）')
        form = Q.QFormLayout(self.metering_group)
        self.measure_window_check = Q.QCheckBox('检测框动态测光窗口')
        self.measure_window_check.setToolTip(
            '点击后独立写入设备并回读确认；不随摄像头参数预设保存或写入。'
            '关闭后保留当前窗口。先关闭场景自动调节，才能手动切换。')
        self.measure_window_check.toggled.connect(self._set_measure_window_enabled)
        form.addRow(self.measure_window_check)
        self.metering_overlay_check = Q.QCheckBox('预览叠加测光窗口')
        self.metering_overlay_check.setChecked(self.metering_overlay)
        self.metering_overlay_check.toggled.connect(self._set_metering_overlay)
        self.metering_overlay_check.setToolTip(
            '默认开启：青色实线为大窗口，紫色虚线为小窗口；两者按同中心叠加。'
            '不会修改原始图像或保存的录像。')
        form.addRow(self.metering_overlay_check)
        self.measure_window_status = Q.QLabel('动态测光状态未确认')
        form.addRow(self.measure_window_status)
        self.metering_state_label = Q.QLabel('未收到设备状态')
        self.metering_state_label.setWordWrap(True)
        self.metering_state_label.setMaximumWidth(300)
        form.addRow('状态', self.metering_state_label)
        self.metering_values_label = Q.QLabel('寄存器 06–0D：-- -- -- -- -- -- -- --')
        self.metering_values_label.setWordWrap(True)
        self.metering_values_label.setMaximumWidth(300)
        self.metering_values_label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        form.addRow('数值', self.metering_values_label)
        actions = Q.QHBoxLayout()
        self.metering_read_button = Q.QPushButton('立即回读')
        self.metering_read_button.clicked.connect(self._read_metering_state)
        self.metering_lowfreq = Q.QCheckBox('低频校验（≤1 Hz）')
        self.metering_lowfreq.setChecked(False)
        actions.addWidget(self.metering_read_button)
        actions.addWidget(self.metering_lowfreq)
        form.addRow(actions)
        self.metering_group.setToolTip('显示最近一次设备反馈；普通反馈不访问 SCCB，回读按钮才会读取硬件。')
        # ``control_panel`` is the inherited QScrollArea; the controls form
        # is its child widget.
        # The camera page has already been assembled by ``_controls`` when
        # this post-construction setup runs. Keep the telemetry panel in that
        # tab so it follows the existing camera controls and sizing rules.
        camera_page = self.camera_preset_group.parentWidget()
        camera_layout = camera_page.layout()
        insert_at = camera_layout.indexOf(self.camera_preset_group) + 1
        camera_layout.insertWidget(max(0, insert_at), self.metering_group)
        self._sync_metering_ui()

    def _set_metering_overlay(self, enabled):
        self.metering_overlay = bool(enabled)
        self._sync_metering_ui()

    def _set_measure_window_ui(self, enabled):
        self.measure_window_enabled = enabled
        blocker = QtCore.QSignalBlocker(self.measure_window_check)
        self.measure_window_check.setChecked(enabled is True)
        del blocker
        self.measure_window_status.setText('动态测光状态未确认' if enabled is None else
                                          '动态测光已开启' if enabled else '动态测光已关闭')
        self._sync_metering_ui()

    def _set_measure_window_enabled(self, enabled):
        if (not self._manual_camera_allowed() or not self.capturing or
                self.state not in (0, 2) or self.measure_window_change_pending or
                not self.client.capabilities & p.CAP_CAMERA_MEASURE_WINDOW):
            self._set_measure_window_ui(self.measure_window_enabled)
            return
        client = self.client
        self.measure_window_change_pending = True
        self._sync_metering_ui()
        def work():
            error = None
            try:
                client.command(p.SET_MEASURE_WINDOW, p.encode_measure_window_enabled(bool(enabled)))
            except Exception as exc:
                error = str(exc)
            try:
                actual = p.decode_measure_window_enabled(client.command(p.GET_MEASURE_WINDOW))
                if actual != bool(enabled) and error is None:
                    error = '设备回读与请求不一致'
            except Exception as exc:
                actual = None
                error = f'{error}; 回读失败：{exc}' if error else f'回读失败：{exc}'
            return actual, error
        def done(result):
            if self.client is not client:
                return
            self.measure_window_change_pending = False
            actual, error = result
            self._set_measure_window_ui(actual)
            self.log_event(f'动态测光开关设置未完成：{error}' if error else
                           f'动态测光窗口已{"开启" if actual else "关闭"}')
        self.submit(work, done)

    def _clear_metering_overlay(self):
        if not hasattr(self, 'metering_overlay_check'):
            return
        # Clear rendered boxes without changing the user's display preference.
        self._dual_overlay_boxes = ()
        self.preview.metering_boxes = ()
        self.preview.update()

    def _metering_live(self):
        return bool(self.client and self.client.capabilities & p.CAP_METERING_STATE and
                    self.capturing and self.state != 4 and not self.headless_algorithm and
                    not self.preview.image is None)

    def _sync_metering_ui(self):
        if not hasattr(self, 'metering_overlay_check'):
            return
        available = bool(self.client and self.client.capabilities & p.CAP_METERING_STATE and
                         self.capturing and self.state != 4 and not self.headless_algorithm)
        live = self._metering_live()
        self.metering_overlay_check.setEnabled(available)
        self.measure_window_check.setEnabled(bool(
            self._manual_camera_allowed() and self.capturing and self.state in (0, 2) and
            self.client.capabilities & p.CAP_CAMERA_MEASURE_WINDOW and
            not self.measure_window_change_pending))
        boxes = ()
        if self.metering_overlay and live and self.metering_state:
            rects = p.metering_rectangles(self.metering_state, self.width, self.height)
            labels = ('大窗口', '小窗口')
            boxes = tuple((QtCore.QRectF(*rect), QtGui.QColor('#42d9e8') if i == 0 else QtGui.QColor('#bf7cff'),
                           QtCore.Qt.SolidLine if i == 0 else QtCore.Qt.DashLine, labels[i])
                          for i, rect in enumerate(rects))
        # Dual recognition draws the palm lane through the generic overlay channel
        # because LiveView exposes only one labeled face box.
        boxes = tuple(boxes) + tuple(getattr(self, '_dual_overlay_boxes', ()))
        self.preview.metering_boxes = boxes
        if hasattr(self, 'preview'):
            self.preview.update()
        if self.metering_state:
            s = self.metering_state
            flags = s['flags']
            status = '运行中' if flags & 1 else '未运行'
            verified = '已回读' if flags & 4 else '未回读'
            source = p.METERING_SOURCES[s['source']]
            self.metering_state_label.setText(f"{status} · {source} · 修订 {s['revision']} · {verified} · {s['read_us']} μs")
            vals = ' '.join(f'{v:02X}' if s['known_mask'] & (1 << i) else '--' for i, v in enumerate(s['values']))
            self.metering_values_label.setText(f'寄存器 06–0D：{vals}')

    def _metering_tick(self):
        self._sync_metering_ui()
        if not self.metering_lowfreq.isChecked() or not self._metering_live() or self.metering_read_pending:
            return
        state = self.metering_state
        if not state or state['flags'] & 4 or state['values_revision'] == self.metering_checked_values_revision:
            return
        now = time.monotonic()
        if now - self.metering_last_read < 1.0 or self.pending:
            return
        self._read_metering_state()

    def _read_metering_state(self):
        if not self.client or not self.client.capabilities & p.CAP_METERING_STATE or self.metering_read_pending:
            return
        client = self.client
        if self.state == 4:
            return
        self.metering_read_pending = True
        self.metering_last_read = time.monotonic()
        def work():
            return p.parse_metering_state(client.command(p.READ_METERING_STATE))
        def done(state):
            self.metering_read_pending = False
            if self.client is client:
                self._accept_metering_state(state)
        self.submit(work, done)

    def _accept_metering_state(self, state):
        old = self.metering_state
        if old and not p.newer_revision(state['revision'], old['revision']) and state['revision'] != old['revision']:
            return
        self.metering_state = state
        if not self.measure_window_change_pending:
            self._set_measure_window_ui(bool(state['flags'] & 2))
        self.metering_revision = state['revision']
        self.metering_checked_values_revision = state['values_revision'] if state['flags'] & 4 else self.metering_checked_values_revision
        self._sync_metering_ui()

    def submit(self, fn, done):
        previous = self.pending
        super().submit(fn, done)
        if self.pending is not None and self.pending is not previous:
            self.pending[0].add_done_callback(lambda future: self._io_ready.emit(None))

    def _fit_vertical_workspace(self):
        available = self.vertical.height()
        if available <= 0:
            return
        tabs_height = max(220, min(300, int(available * 0.32)))
        self.vertical.setSizes([max(1, available - tabs_height), tabs_height])

    def showEvent(self, event):
        super().showEvent(event)
        QtCore.QTimer.singleShot(0, self._fit_vertical_workspace)
        QtCore.QTimer.singleShot(0, self._restore_workspace_sizes)

    def _compact_preview_toolbar(self):
        center_layout = self.preview.parentWidget().layout()
        header_index = center_layout.indexOf(self.stream_info)
        center_layout.removeWidget(self.stream_info)
        self.preview_controls = Q.QWidget()
        header = Q.QHBoxLayout(self.preview_controls)
        header.setContentsMargins(0, 0, 0, 0)
        header.addWidget(self.stream_info, 1)
        self.algorithm_rotation = Q.QComboBox()
        self.algorithm_rotation.setObjectName('cameraOrientation')
        self.algorithm_rotation.setAccessibleName('摄像头安装角度')
        self.algorithm_rotation.setToolTip('摄像头相对正立方向的顺时针安装角度，直接传给引擎；画面逆时针旋回正立。选择即生效，连续检测自动停启。')
        for degrees in (0, 90, 180, 270):
            self.algorithm_rotation.addItem(f'{degrees}°', degrees)
        self.algorithm_rotation.setCurrentIndex(-1)
        self.algorithm_rotation.setPlaceholderText("未读取")
        self.algorithm_rotation.setMinimumWidth(80)
        label = Q.QLabel('摄像头角度')
        label.setBuddy(self.algorithm_rotation)
        header.addWidget(label)
        header.addWidget(self.algorithm_rotation)
        self.rotation_status = Q.QLabel('未连接')
        header.addWidget(self.rotation_status)
        self.algorithm_rotation.setEnabled(False)
        self.algorithm_rotation.currentIndexChanged.connect(self._apply_rotation)
        center_layout.insertWidget(header_index, self.preview_controls)
        self.preview.set_rotation(0)
        row_index = center_layout.indexOf(self.flow_status)
        center_layout.removeWidget(self.flow_status)
        center_layout.removeWidget(self.footer)
        self.business_toolbar = Q.QWidget()
        row = Q.QHBoxLayout(self.business_toolbar)
        row.setContentsMargins(0, 0, 0, 0)
        self.flow_status.setMinimumHeight(0)
        status_policy = Q.QSizePolicy(Q.QSizePolicy.Ignored, Q.QSizePolicy.Preferred)
        status_policy.setHeightForWidth(True)
        self.flow_status.setSizePolicy(status_policy)
        self.flow_status.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        self.footer.setSizePolicy(Q.QSizePolicy.Ignored, Q.QSizePolicy.Preferred)
        actions = self.footer.layout()
        for index in range(actions.count()):
            actions.itemAt(index).widget().setSizePolicy(Q.QSizePolicy.Maximum, Q.QSizePolicy.Fixed)
        actions.insertStretch(0)
        row.addWidget(self.flow_status, 1)
        row.addWidget(self.footer, 1)
        center_layout.insertWidget(row_index, self.business_toolbar)

    def _set_rotation(self, degrees):
        self.rotation_applied = degrees
        blocker = QtCore.QSignalBlocker(self.algorithm_rotation)
        self.algorithm_rotation.setCurrentIndex(
            -1 if degrees is None else self.algorithm_rotation.findData(degrees))
        del blocker
        # Unknown orientation shows raw pixels, never the previous device's transform.
        self.preview.set_rotation(0 if degrees is None else (360 - degrees) % 360)
        self.rotation_status.setText('角度未确认' if degrees is None else f'已生效 {degrees}°')

    def _set_image_tuning_ui(self, enabled, available=None):
        self.image_tuning_enabled = enabled
        blocker = QtCore.QSignalBlocker(self.image_tuning_check)
        self.image_tuning_check.setChecked(bool(enabled))
        del blocker
        if available is None:
            available = bool(self.client and self.client.capabilities & p.CAP_IMAGE_TUNING_CONTROL)
        manual_active = bool(self.manual_exposure and self.manual_exposure.active)
        self.image_tuning_check.setEnabled(bool(available and not self.pending and not manual_active))
        if not self.client:
            status = '未连接'
        elif not available:
            status = '固件不支持自动调节开关'
        elif enabled is None:
            status = '开关状态未确认，请重试或重新连接'
        else:
            status = '自动调节已开启；关闭后可手动调整摄像头' if enabled else '仅识别场景，不自动调节参数'
        self.image_tuning_status.setText(status)
        self._update_camera_control_state()

    def _set_image_tuning_enabled(self, enabled):
        if (not self.client or self.pending or
                (self.manual_exposure and self.manual_exposure.active) or
                not self.client.capabilities & p.CAP_IMAGE_TUNING_CONTROL):
            self._set_image_tuning_ui(self.image_tuning_enabled)
            return
        client = self.client
        def work():
            error = None
            try:
                client.command(p.SET_IMAGE_TUNING, p.encode_image_tuning_enabled(bool(enabled)))
            except Exception as exc:
                error = str(exc)
            # Even a lost acknowledgement may have changed the device state.
            try:
                actual = p.decode_image_tuning_enabled(client.command(p.GET_IMAGE_TUNING))
            except Exception as exc:
                actual = None
                error = f'{error}; 回读失败：{exc}' if error else f'回读失败：{exc}'
            controls, fps = None, None
            if actual is False:
                try:
                    if client.capabilities & p.CAP_CAMERA_CONTROLS:
                        controls = p.parse_camera_controls(client.command(p.GET_CAMERA_CONTROLS))
                    if client.capabilities & p.CAP_CAMERA_TIMING:
                        fps = p.decode_camera_fps(client.command(p.GET_CAMERA_FPS))
                except Exception as exc:
                    error = f'{error}; 参数刷新失败：{exc}' if error else f'参数刷新失败：{exc}'
            return actual, error, controls, fps
        def done(value):
            if self.client is not client:
                return
            actual, error, controls, fps = value
            if controls is not None:
                self._set_camera_control_values(controls)
            if fps:
                combo = self.camera_preset_widgets['fps']
                combo.blockSignals(True)
                index = combo.findData(fps)
                if index < 0:
                    combo.addItem(f'{fps} fps', fps)
                    index = combo.count() - 1
                combo.setCurrentIndex(index)
                combo.blockSignals(False)
                self._preset_fps = fps
                exposure = self.camera_preset_widgets['exposure_lines']
                exposure.setRange(0, exposure_limit(fps))
                for control in controls or ():
                    if control.control_id == p.CAMERA_EXPOSURE:
                        exposure.setValue(control.current)
            self._set_image_tuning_ui(actual)
            if error:
                self.log_event(f'场景调节开关更新异常：{error}')
            else:
                self.log_event('场景自动调节已开启' if actual else '已关闭场景自动调节，仅保留场景识别')
        self.submit(work, done)

    def _apply_rotation(self, index=None):
        if (not self.client or self.pending or self.state not in (0, 2) or self.workflow or
                not self.client.capabilities & p.CAP_ALGORITHM_ROTATION):
            return
        if not self._selected_algorithm_supported():
            return
        client = self.client
        requested = self.algorithm_rotation.currentData()
        payload = p.encode_rotation(requested)
        restart = self.state == 2
        start_command = p.PALM_START if self.algorithm == p.ALGO_PALM else p.START_ALGORITHM
        self.rotation_applied = None
        self.rotation_status.setText('正在设置…')
        self.algorithm_rotation.setEnabled(False)
        def work():
            error = None
            value = None
            status = None
            camera = None
            try:
                if restart:
                    client.command(p.STOP_ALGORITHM)
                p.decode_rotation(client.command(p.SET_ROTATION, payload))
                value = p.decode_rotation(client.command(p.GET_ROTATION))
                if value != requested:
                    raise ValueError('设备角度读回不一致')
                if restart:
                    client.command(start_command)
            except Exception as exc:
                error = str(exc)
                # Report actual device state after partial failure, never a guessed value.
                try:
                    value = p.decode_rotation(client.command(p.GET_ROTATION))
                except Exception:
                    value = None
            try:
                status = struct.unpack('<5I', client.command(p.STATUS))
                camera = bool(struct.unpack('<I', client.command(p.CAMERA_STATUS))[0])
            except Exception as exc:
                error = error or str(exc)
            return value, status, camera, error
        def done(result):
            if self.client is not client:
                return
            value, status, camera, error = result
            self._set_rotation(value)
            if status is not None:
                self.state, self.minimum_session = status[:2]
            if camera is not None:
                self.capturing = camera
            self.clear_frames()
            if self.recorder:
                self.recorder.add(dict(event='camera_orientation_changed', camera_orientation=value, error=error))
            if error:
                self.log_event(f'角度设置未完成：{error}')
            else:
                self.log_event(f'摄像头安装角度 {value}°，引擎同值，画面逆时针旋回正立')
        self.submit(work, done)

    def set_preview_mode(self, enabled):
        super().set_preview_mode(enabled)
        self.preview_controls.setVisible(not enabled)

    def _results_panel(self):
        panel = super()._results_panel()
        self.register_button.setText('摄像头注册')
        self.register_button.setToolTip('自动启动摄像头和所选算法，采样、查重通过后保存到设备。')
        self.upload.setToolTip('选择图片并预览，确认后自动启动算法并注册到设备。')
        hint = Q.QLabel('注册会自动启动算法，无需提前启动。\n业务自动保存图像、结果和事件到左侧保存目录。')
        hint.setWordWrap(True)
        self.registry_group.layout().insertWidget(0, hint)
        self.registry_target_widget = Q.QWidget()
        target_layout = Q.QHBoxLayout(self.registry_target_widget)
        target_layout.setContentsMargins(0, 0, 0, 0)
        target_layout.addWidget(Q.QLabel('管理注册库：'))
        self.registry_target_buttons = Q.QButtonGroup(self.registry_target_widget)
        for text, algo in (('人脸', p.ALGO_FACE), ('掌静脉', p.ALGO_PALM)):
            btn = Q.QRadioButton(text)
            self.registry_target_buttons.addButton(btn, algo)
            target_layout.addWidget(btn)
        self.registry_target_buttons.button(p.ALGO_FACE).setChecked(True)
        self.registry_target_buttons.idToggled.connect(
            lambda _id, checked: self._registry_target_changed() if checked else None)
        target_layout.addStretch(1)
        self.registry_group.layout().insertWidget(1, self.registry_target_widget)
        self.registry_target_widget.setVisible(False)
        enroll_row = Q.QHBoxLayout()
        self.register_face_button = Q.QPushButton('注册人脸')
        self.register_face_button.setToolTip('保持常驻引擎，单独执行人脸摄像头注册。')
        self.register_face_button.clicked.connect(
            lambda: self.begin_workflow('register', target_algorithm=p.ALGO_FACE))
        self.register_palm_button = Q.QPushButton('注册掌静脉')
        self.register_palm_button.setToolTip('保持常驻引擎，单独执行掌静脉摄像头注册。')
        self.register_palm_button.clicked.connect(
            lambda: self.begin_workflow('register', target_algorithm=p.ALGO_PALM))
        enroll_row.addWidget(self.register_face_button)
        enroll_row.addWidget(self.register_palm_button)
        self.registry_group.layout().insertLayout(2, enroll_row)
        self.register_face_button.setVisible(False)
        self.register_palm_button.setVisible(False)
        image_enroll_row = Q.QHBoxLayout()
        self._register_face_image_tooltip = '选择正立人脸图片并预览，确认后上传并注册到设备（人脸图片仍需通过活体检查）。'
        self._register_palm_image_tooltip = '选择正立掌静脉图片并预览，确认后上传并注册到设备。'
        self.register_face_image_button = Q.QPushButton('图片注册人脸…')
        self.register_face_image_button.setToolTip(self._register_face_image_tooltip)
        self.register_face_image_button.clicked.connect(
            lambda: self.register_image(target_algorithm=p.ALGO_FACE))
        self.register_palm_image_button = Q.QPushButton('图片注册掌静脉…')
        self.register_palm_image_button.setToolTip(self._register_palm_image_tooltip)
        self.register_palm_image_button.clicked.connect(
            lambda: self.register_image(target_algorithm=p.ALGO_PALM))
        image_enroll_row.addWidget(self.register_face_image_button)
        image_enroll_row.addWidget(self.register_palm_image_button)
        self.registry_group.layout().insertLayout(3, image_enroll_row)
        self.register_face_image_button.setVisible(False)
        self.register_palm_image_button.setVisible(False)
        self.result_labels['paper_attack'] = Q.QLabel('--')
        self.result_labels['paper_attack'].setWordWrap(True)
        self.result_labels['paper_attack'].setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.result_labels['scores'].parentWidget().layout().addRow(
            '纸张攻击', self.result_labels['paper_attack'])
        self.result_labels['palm_compare'] = Q.QLabel('--')
        self.result_labels['palm_compare'].setWordWrap(True)
        self.result_labels['palm_compare'].setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.result_labels['scores'].parentWidget().layout().addRow(
            '掌静脉比对', self.result_labels['palm_compare'])
        self.result_labels['palm_hand'] = Q.QLabel('--')
        self.result_labels['palm_quality'] = Q.QLabel('--')
        self.result_labels['palm_hand'].setWordWrap(True)
        self.result_labels['palm_quality'].setWordWrap(True)
        self.result_labels['palm_keypoints'] = Q.QLabel('--')
        self.result_labels['palm_keypoints'].setWordWrap(True)
        self.result_labels['palm_keypoints'].setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.result_labels['scores'].parentWidget().layout().addRow(
            '手别', self.result_labels['palm_hand'])
        self.result_labels['scores'].parentWidget().layout().addRow(
            '样本质量', self.result_labels['palm_quality'])
        self.result_labels['scores'].parentWidget().layout().addRow(
            '关键点', self.result_labels['palm_keypoints'])
        for key, title in (('scene', '光照'), ('tuning_mode', '调参模式')) + BRIGHTNESS_FIELDS:
            label = self.result_labels[key] = Q.QLabel('—')
            label.setWordWrap(True)
            form = self.result_labels['scores'].parentWidget().layout()
            form.addRow(title, label)
            if key in ('brightness_face', 'brightness_palm'):
                label.setStyleSheet('font-size: 12pt; font-weight: bold;')
                form.labelForField(label).setStyleSheet('font-size: 12pt; font-weight: bold;')
            form.setRowVisible(label, False)
        self.dual_group = Q.QGroupBox('双路识别结果')
        dual_layout = Q.QVBoxLayout(self.dual_group)
        for lane, name in ((p.ALGO_FACE, '人脸 lane'), (p.ALGO_PALM, '掌静脉 lane')):
            card = Q.QGroupBox(name)
            card_layout = Q.QFormLayout(card)
            labels = {}
            for key, title in (('status', '状态'), ('detect', '检测'),
                               ('quality', '活体 / 质量'), ('scores', 'Top1 / Top2'),
                               ('margin', '间隔'), ('identity', 'ID')):
                label = Q.QLabel('--')
                label.setWordWrap(True)
                label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
                card_layout.addRow(title, label)
                labels[key] = label
            dual_layout.addWidget(card)
            self.dual_cards[lane] = (card, labels)
        self.dual_group.setObjectName('dualBusinessResults')
        self.dual_group.setVisible(False)
        panel.layout().addWidget(self.dual_group)
        self.initialize_button = self.button('初始化全部生物识别数据…', self.initialize_storage,
                                             self.registry_group.layout())
        return panel

    def _registry_target_changed(self):
        if not self._face_first_unified():
            return
        name = '掌静脉' if self._registry_algorithm() == p.ALGO_PALM else '人脸'
        self.registry_group.setTitle(name + '注册库管理')
        self.registry.clear()
        if self.client and not self.pending and not self.workflow:
            self.command(face.REGISTRY)

    def clear_registry(self):
        algorithm = self._registry_algorithm()
        if algorithm == p.ALGO_BOTH:
            self.log_event('人脸 + 掌静脉模式仅支持连续识别，请切换到单算法管理注册库')
            return
        if not self._selected_algorithm_supported(algorithm):
            return
        name = '掌静脉' if algorithm == p.ALGO_PALM else '人脸'
        answer = Q.QMessageBox.question(self, f'清空{name}库',
            f'确定删除设备上的全部{name}注册数据吗？此操作无法撤销。',
            Q.QMessageBox.Yes | Q.QMessageBox.No, Q.QMessageBox.No)
        if answer == Q.QMessageBox.Yes:
            self.command(face.DELETE, struct.pack('<I', 0xffffffff),
                         after=lambda: self.command(face.REGISTRY))

    def initialize_storage(self):
        answer = Q.QMessageBox.question(self, '初始化注册数据',
            '此操作将清除设备中全部人脸和掌静脉注册数据，无法撤销。是否继续？',
            Q.QMessageBox.Yes | Q.QMessageBox.No, Q.QMessageBox.No)
        if answer == Q.QMessageBox.Yes:
            self.command(p.BIO_INITIALIZE, struct.pack('<I', 0x42494f31),
                         after=lambda: self.command(face.REGISTRY))

    @property
    def algorithm(self):
        return self.algorithm_buttons.checkedId()

    def _write_image_tuning_ranges(self):
        values = [w.value() * 100 for w in self.image_tuning_range_widgets]
        if values[0] >= values[1] or values[2] >= values[3]:
            self.log_event('亮度范围无效：下限必须小于上限'); return
        self.command(p.SET_IMAGE_TUNING_CONFIG, p.encode_image_tuning_config(*values))

    def _controls(self):
        panel = super()._controls()
        for group in panel.findChildren(Q.QGroupBox):
            if group.title() == '算法控制':
                group.setTitle('算法调试')
                for label in group.findChildren(Q.QLabel):
                    label.setText('持续查看检测、特征和比对结果；注册业务会自动管理算法启停。')
        self.mode = Q.QGroupBox('算法类型')
        group_layout = Q.QHBoxLayout(self.mode)
        self.algorithm_buttons = Q.QButtonGroup(self.mode)
        for name, algorithm in (('人脸', p.ALGO_FACE), ('掌静脉', p.ALGO_PALM),
                                ('人脸 + 掌静脉', p.ALGO_BOTH)):
            button = Q.QRadioButton(name)
            self.algorithm_buttons.addButton(button, algorithm)
            group_layout.addWidget(button, 1)
        self.algorithm_buttons.button(p.ALGO_FACE).setChecked(True)
        self.algorithm_buttons.idToggled.connect(lambda _id, checked: self.mode_changed() if checked else None)
        self.mode.setStyleSheet('''
            QRadioButton { spacing: 8px; padding: 5px 0; }
            QRadioButton::indicator { width: 14px; height: 14px; border-radius: 8px;
                border: 1px solid #5d8793; background: #111a21; }
            QRadioButton::indicator:checked { border: 4px solid #f3c969;
                width: 8px; height: 8px; background: #111a21; }
            QRadioButton::indicator:disabled { border-color: #40515b; }
        ''')
        panel.layout().insertWidget(1, self.mode)

        self.image_tuning_range_group = Q.QGroupBox('场景调节亮度范围')
        range_form = Q.QFormLayout(self.image_tuning_range_group)
        self.image_tuning_range_widgets = []
        for title, value in (('人脸下限', 100), ('人脸上限', 150), ('掌静脉下限', 75), ('掌静脉上限', 125)):
            w = NoWheelSpinBox(); w.setRange(0, 255); w.setValue(value); w.setSuffix('')
            self.image_tuning_range_widgets.append(w); range_form.addRow(title, w)
        buttons = Q.QHBoxLayout()
        read = Q.QPushButton('从设备读取'); read.clicked.connect(lambda: self.command(p.GET_IMAGE_TUNING_CONFIG))
        write = Q.QPushButton('写入设备'); write.clicked.connect(self._write_image_tuning_ranges)
        buttons.addWidget(read); buttons.addWidget(write); range_form.addRow(buttons)
        panel.layout().insertWidget(2, self.image_tuning_range_group)

        self.camera_preset_group = Q.QGroupBox('GC0328 参数预设')
        preset_form = Q.QFormLayout(self.camera_preset_group)
        self.camera_preset_select = Q.QComboBox()
        self.camera_preset_select.currentIndexChanged.connect(self._load_selected_camera_preset)
        preset_form.addRow('型号', Q.QLabel(MODEL_GC0328))
        preset_form.addRow('预设', self.camera_preset_select)
        preset_actions = Q.QHBoxLayout()
        for text, callback in (('新建', self.new_camera_preset),
                               ('保存', self.save_camera_preset),
                               ('删除', self.delete_camera_preset),
                               ('导入', self.import_camera_presets),
                               ('导出', self.export_camera_presets)):
            button = Q.QPushButton(text)
            button.clicked.connect(callback)
            preset_actions.addWidget(button)
        preset_form.addRow(preset_actions)
        fields = (
            ('contrast_d3', 'P0:0xD3 对比度', 0, 0xff, True),
            ('contrast_center_d4', 'P0:0xD4 对比度中心', 0, 0xff, True),
            ('brightness_d5', 'P0:0xD5 亮度', 0, 0xff, True),
            ('target_y', 'P1:0x13 Target Y', 0, 0xff, True),
            ('max_post_gain', 'P1:0x21 最大 post gain', 0, 0xff, True),
            ('max_pre_gain', 'P1:0x22 最大 pre gain', 0, 0xff, True),
            ('exposure_lines', '曝光时间（行）', 0, 480, False),
        )
        parameter_help = {
            'contrast_d3': '范围：0x00～0xFF，默认 0x40。采用 2.6 定点格式，倍率＝寄存器值÷64。\n'
                '0x20＝0.5 倍，0x40＝1 倍，0x80＝2 倍，0xFF 约为 3.98 倍。\n'
                '以 P0:0xD4 为中心调整亮度对比度；低于 0x40 减弱对比，'
                '高于 0x40 增强对比，过高可能丢失亮部和暗部细节。',
            'contrast_center_d4': '范围：0x00～0xFF（0～255），默认 0x80（128）。\n'
                '指定亮度对比度调整的中心值，配合 P0:0xD3 使用。'
                '建议先保持 0x80 调整对比度，再按画面效果微调中心；'
                '它不是 AEC 的目标亮度，也不是曝光时间。',
            'brightness_d5': '范围：0x00～0xFF（原始字节），默认 0x00。\n'
                '亮度偏移为有符号值：0x00 不偏移；0x01～0x7F 增亮；'
                '0x80～0xFF 表示负偏移（-128～-1）。\n'
                '这是图像亮度偏移，不改变曝光时间；十六进制数值越大不一定越亮。',
            'target_y': '范围：0x00～0xFF（0～255），默认 0x80。\n'
                'AEC 的目标亮度。提高目标值通常让自动曝光追求更亮的画面；'
                '实际效果受曝光模式、曝光时间和增益上限限制。',
            'max_post_gain': '范围：0x00～0xFF（原始寄存器值），默认 0xC0。\n'
                'AEC 可使用的后级数字增益上限，不是当前实际增益。'
                '提高上限可允许暗处进一步增亮，也可能放大噪声；'
                '当前增益未触及上限时，修改此值可能没有明显效果。',
            'max_pre_gain': '范围：0x00～0xFF（原始寄存器值），默认 0x60。\n'
                'AEC 可使用的前级数字增益上限，不是当前实际增益。'
                '提高上限可允许暗处进一步增亮，也可能放大噪声；'
                '效果取决于当前 AEC 模式和曝光状态。',
            'exposure_lines': '范围和默认值随帧率变化：24 fps 为 480 行，12 fps 为 960 行；不是毫秒。\n'
                '曝光时长＝行数×单行时间，单行时间取决于 XCLK 和行时序。'
                '增大通常使画面变亮，也增加运动模糊。\n'
                '改变帧率时曝光按反比缩放。从设备读取 P1:0x2B～0x32 四组曝光配置'
                '（0～4095 行），四组一致才显示；超过当前帧率允许范围时只能查看。',
        }
        for key, label, minimum, maximum, hexadecimal in fields:
            widget = HexSpinBox() if hexadecimal else NoWheelSpinBox()
            widget.setRange(minimum, maximum)
            widget.setFixedWidth(82)
            widget.setToolTip(parameter_help[key])
            self.camera_preset_widgets[key] = widget
            parameter_label = Q.QLabel(label)
            parameter_label.setToolTip(parameter_help[key])
            parameter_label.setBuddy(widget)
            preset_form.addRow(parameter_label, widget)
            if key == 'contrast_center_d4':
                hint = Q.QLabel('D3：0x20＝0.5 倍，0x40＝1 倍，0x80＝2 倍。\n'
                               'D4：对比度中心，建议从 0x80（128）开始。')
                hint.setWordWrap(True)
                preset_form.addRow(hint)
        self.camera_actual_exposure = Q.QLabel('—')
        self.camera_actual_exposure.setToolTip(
            '点击“从设备读取”后显示 P0:0x03、P0:0x04 的实际曝光行数；不自动刷新。')
        preset_form.addRow('回读曝光时间(P0:0x03, P0:0x04)', self.camera_actual_exposure)
        self.camera_preset_widgets['fps'] = NoWheelComboBox()
        for fps in p.CAMERA_FPS_OPTIONS:
            self.camera_preset_widgets['fps'].addItem(f'{fps} fps', fps)
        self.camera_preset_widgets['fps'].currentIndexChanged.connect(self._preset_fps_changed)
        preset_form.addRow('传感器帧率', self.camera_preset_widgets['fps'])
        preset_form.labelForField(self.camera_preset_widgets['fps']).setToolTip(
            '可调范围：连接后以设备上报的可用档位为准，取决于 XCLK 和传感器时序。\n'
            '调节帧间消隐以改变传感器帧率；不等于上位机实际收到的预览帧率。'
            '列表中的约值是时序计算值，不是实测值。降低帧率会按比例延长固定曝光。')
        self.camera_preset_apply = Q.QPushButton('写入设备')
        self.camera_preset_apply.clicked.connect(self.apply_camera_preset)
        preset_form.addRow(self.camera_preset_apply)
        self.camera_preset_read = Q.QPushButton('从设备读取')
        self.camera_preset_read.setToolTip('摄像头启动后读取当前寄存器、曝光配置、实际曝光及设备帧率配置；不自动保存预设')
        self.camera_preset_read.clicked.connect(self.read_camera_preset)
        preset_form.addRow(self.camera_preset_read)
        self._refresh_camera_preset_list()
        panel.layout().insertWidget(2, self.camera_preset_group)

        self.tuning_profile_group = Q.QGroupBox('自动调档九档曝光（行）')
        profile_form = Q.QFormLayout(self.tuning_profile_group)
        self.tuning_profile_values = []
        for index, level in enumerate(range(-4, 5)):
            spin = NoWheelSpinBox()
            spin.setRange(1, 960)
            spin.setValue(p.DEFAULT_TUNING_PROFILE[index])
            spin.setFixedWidth(90)
            self.tuning_profile_values.append(spin)
            profile_form.addRow(f'{level:+d} 档', spin)
        profile_actions = Q.QHBoxLayout()
        self.tuning_profile_read = Q.QPushButton('从设备读取')
        self.tuning_profile_read.clicked.connect(self.read_tuning_profile)
        self.tuning_profile_apply = Q.QPushButton('应用到设备')
        self.tuning_profile_apply.clicked.connect(self.apply_tuning_profile)
        self.tuning_profile_reset = Q.QPushButton('恢复默认')
        self.tuning_profile_reset.clicked.connect(self.reset_tuning_profile)
        profile_actions.addWidget(self.tuning_profile_read)
        profile_actions.addWidget(self.tuning_profile_apply)
        profile_actions.addWidget(self.tuning_profile_reset)
        profile_form.addRow(profile_actions)
        self.tuning_profile_status = Q.QLabel('仅配置自动调档基准；在线更新不切换当前档位')
        self.tuning_profile_status.setWordWrap(True)
        profile_form.addRow('状态', self.tuning_profile_status)
        panel.layout().insertWidget(2, self.tuning_profile_group)

        self.image_tuning_group = Q.QGroupBox('场景识别与自动调节')
        tuning_form = Q.QFormLayout(self.image_tuning_group)
        self.image_tuning_check = Q.QCheckBox('识别场景后自动调节摄像头')
        self.image_tuning_check.setChecked(self.image_tuning_default_enabled)
        self.image_tuning_check.setToolTip(
            '默认开启。关闭后仍继续识别并上报场景，但不会自动写入摄像头寄存器；'
            '开关不写入 Flash，设备重启后恢复开启。')
        self.image_tuning_check.toggled.connect(self._set_image_tuning_enabled)
        tuning_form.addRow(self.image_tuning_check)
        self.image_tuning_status = Q.QLabel('未连接')
        self.image_tuning_status.setWordWrap(True)
        tuning_form.addRow('状态', self.image_tuning_status)
        panel.layout().insertWidget(3, self.image_tuning_group)

        self.camera_reg_group = Q.QGroupBox('摄像头寄存器')
        register_form = Q.QFormLayout(self.camera_reg_group)
        self.camera_reg_format = Q.QComboBox()
        for index, name in enumerate(p.REG_FORMAT_NAMES):
            self.camera_reg_format.addItem(name, index)
        self.camera_reg_timing = Q.QComboBox()
        self.camera_reg_timing.addItem('立即读写', p.REG_TIMING_IMMEDIATE)
        self.camera_reg_id = HexSpinBox()
        self.camera_reg_id.setRange(0, 0x7f)
        self.camera_reg_page = HexSpinBox()
        self.camera_reg_page.setRange(0, 3)
        self.camera_reg_addr = HexSpinBox()
        self.camera_reg_addr.setRange(0, 0xff)
        self.camera_reg_data = HexSpinBox()
        self.camera_reg_data.setRange(0, 0xff)
        self.camera_reg_read = Q.QPushButton('读')
        self.camera_reg_write = Q.QPushButton('写')
        self.camera_reg_file = Q.QPushButton('文件读写…')
        self.camera_reg_read.clicked.connect(self.read_camera_register)
        self.camera_reg_write.clicked.connect(self.write_camera_register)
        self.camera_reg_file.clicked.connect(self.camera_register_file_io)
        register_form.addRow('地址/数据格式', self.camera_reg_format)
        register_form.addRow('I2C 读写时机', self.camera_reg_timing)
        register_form.addRow('设备地址（7 位）', self.camera_reg_id)
        register_form.addRow('页', self.camera_reg_page)
        register_form.addRow('寄存器地址', self.camera_reg_addr)
        register_form.addRow('数据', self.camera_reg_data)
        register_actions = Q.QHBoxLayout()
        register_actions.addWidget(self.camera_reg_read, 1)
        register_actions.addWidget(self.camera_reg_write, 1)
        register_actions.addWidget(self.camera_reg_file, 1)
        register_form.addRow(register_actions)
        panel.layout().insertWidget(3, self.camera_reg_group)
        self.camera_reg_group.setVisible(True)

        self._build_manual_exposure_group()

        capture_layout = self.output.parentWidget().layout()
        for widget in (self.output, self.choose_output, self.start_button, self.preview_button):
            capture_layout.removeWidget(widget)
        directory_row = Q.QHBoxLayout()
        self.output.setMinimumWidth(0)
        self.output.setSizePolicy(Q.QSizePolicy.Expanding, Q.QSizePolicy.Fixed)
        directory_row.addWidget(self.output, 1)
        self.choose_output.setText('')
        self.choose_output.setIcon(self.style().standardIcon(Q.QStyle.SP_DirOpenIcon))
        self.choose_output.setIconSize(QtCore.QSize(18, 18))
        self.choose_output.setFixedSize(32, 32)
        self.choose_output.setStyleSheet('padding: 0;')
        self.choose_output.setToolTip('选择保存目录')
        self.choose_output.setAccessibleName('选择保存目录')
        directory_row.addWidget(self.choose_output)
        capture_layout.insertLayout(0, directory_row)
        capture_actions = Q.QHBoxLayout()
        for widget, text in ((self.start_button, '采集'), (self.preview_button, '预览')):
            widget.setText(text)
            widget.setSizePolicy(Q.QSizePolicy.Expanding, Q.QSizePolicy.Fixed)
            capture_actions.addWidget(widget, 1)
        capture_layout.insertLayout(1, capture_actions)

        self.params.setTitle('人脸算法参数')
        for button in self.params.findChildren(Q.QPushButton):
            if button.text() == '默认':
                button.setText('恢复固件推荐值')
                button.setToolTip('恢复并保存整组人脸、级联活体和纸张检测推荐参数')
        self.recog_block_size = NoWheelSpinBox()
        self.recog_block_size.setObjectName('recogBlockSizeThreshold')
        self.recog_block_size.setRange(1, 0x7fffffff)
        self.recog_block_size.setValue(p.DEFAULT_RECOG_BLOCK_SIZE)
        self.recog_block_size.setToolTip('PARAM_DOOR_RECOG_BLOCK_SIZE_THRES（50013），默认 5 帧。'
                                       '需支持此参数的 MOSS 固件；保存后下次启动算法生效。')
        self.recog_block_size.setEnabled(False)
        form = self.params.layout()
        # Move the shared form's action row below both face parameter groups.
        actions = form.takeRow(form.rowCount() - 1).fieldItem.layout()
        actions.setContentsMargins(0, 0, 0, 0)
        self.face_config_actions = Q.QWidget()
        self.face_config_actions.setLayout(actions)
        form.addRow('识别输出间隔（帧）', self.recog_block_size)
        self.ext2_params = Q.QGroupBox('级联活体与纸张检测')
        ext2_form = Q.QFormLayout(self.ext2_params)
        (cascade_thr, cascade_hi, paper_enable, paper_out,
         paper_pro, paper_nms, paper_size) = p.DEFAULT_FACE_CONFIG_EXT2
        self.cascade_threshold = NoWheelDoubleSpinBox()
        self.cascade_high = NoWheelDoubleSpinBox()
        for box, value, tip in (
                (self.cascade_threshold, cascade_thr, 'PARAM_FACE_CASCADE_THR（30002）'),
                (self.cascade_high, cascade_hi, 'PARAM_FACE_CASCADE_HI（30003）')):
            box.setRange(0, 1)
            box.setDecimals(4)
            box.setSingleStep(.005)
            box.setValue(value)
            box.setToolTip(tip)
        self.paper_enable = Q.QCheckBox('启用纸张检测（PARAM_PAPER_DETECT，50014）')
        self.paper_enable.setChecked(bool(paper_enable))
        self.paper_out_threshold = NoWheelDoubleSpinBox()
        self.paper_pro_threshold = NoWheelDoubleSpinBox()
        self.paper_nms_threshold = NoWheelDoubleSpinBox()
        for box, value, tip in (
                (self.paper_out_threshold, paper_out, 'PARAM_PAPER_OUT_THRES（60001）'),
                (self.paper_pro_threshold, paper_pro, 'PARAM_PAPER_PROTHRES（60002）'),
                (self.paper_nms_threshold, paper_nms, 'PARAM_PAPER_NMS_THRES（60003）')):
            box.setRange(0, 1)
            box.setDecimals(4)
            box.setSingleStep(.01)
            box.setValue(value)
            box.setToolTip(tip)
        self.paper_pixel_size = NoWheelDoubleSpinBox()
        self.paper_pixel_size.setRange(.01, 10000)
        self.paper_pixel_size.setDecimals(2)
        self.paper_pixel_size.setSingleStep(.5)
        self.paper_pixel_size.setValue(paper_size)
        self.paper_pixel_size.setToolTip('PARAM_PAPER_PIXESIZE（60004），默认 14 像素，必须为有限正数')
        ext2_hint = Q.QLabel('级联区间低于下限判为攻击，高于上限判为活体；纸张攻击始终独立阻止注册与识别。')
        ext2_hint.setWordWrap(True)
        ext2_hint.setObjectName('fieldHint')
        ext2_form.addRow(ext2_hint)
        ext2_form.addRow('级联活体下限（默认 0.865）', self.cascade_threshold)
        ext2_form.addRow('级联活体上限（默认 0.95）', self.cascade_high)
        ext2_form.addRow(self.paper_enable)
        ext2_form.addRow('纸张输出阈值（默认 0.65）', self.paper_out_threshold)
        ext2_form.addRow('纸张置信度阈值', self.paper_pro_threshold)
        ext2_form.addRow('纸张 NMS 阈值', self.paper_nms_threshold)
        ext2_form.addRow('纸张最小像素尺寸（默认 14）', self.paper_pixel_size)
        self.paper_enable.toggled.connect(self._set_paper_controls_enabled)
        self._set_paper_controls_enabled(self.paper_enable.isChecked())
        self.ext2_params.setVisible(False)
        self.business_group.setTitle('注册与识别参数')
        self.palm_params = Q.QGroupBox('掌静脉算法参数')
        form = Q.QFormLayout(self.palm_params)
        self.palm_threshold = NoWheelDoubleSpinBox()
        self.palm_threshold.setRange(.001, 1)
        self.palm_threshold.setDecimals(3)
        self.palm_threshold.setValue(.7)
        form.addRow('检测阈值', self.palm_threshold)
        button = Q.QPushButton('应用检测阈值')
        button.clicked.connect(lambda: self.command(p.SET_PALM_CONFIG, struct.pack('<f', self.palm_threshold.value())))
        form.addRow(button)
        self.palm_area = NoWheelDoubleSpinBox()
        self.palm_area.setRange(1, 90)
        self.palm_area.setDecimals(1)
        self.palm_area.setSuffix(' %')
        self.palm_area.setValue(30)
        form.addRow('关键点最小面积占比', self.palm_area)
        self.palm_area_apply = Q.QPushButton('应用面积门槛并读回')
        self.palm_area_apply.clicked.connect(lambda: self.command(p.SET_PALM_AREA,
            struct.pack('<f', self.palm_area.value()/100), after=lambda: self.command(p.GET_PALM_AREA)))
        form.addRow(self.palm_area_apply)
        panel.layout().insertWidget(panel.layout().count() - 1, self.palm_params)
        self.business_params = {}
        for algorithm, name, threshold in ((p.ALGO_FACE, '人脸', .9), (p.ALGO_PALM, '掌静脉', .65)):
            group = Q.QGroupBox(name + '业务参数')
            form = Q.QFormLayout(group)
            match = NoWheelDoubleSpinBox()
            duplicate = NoWheelDoubleSpinBox()
            for widget in (match, duplicate):
                widget.setRange(0, 1)
                widget.setDecimals(3)
                widget.setValue(threshold)
            timeout = NoWheelSpinBox()
            timeout.setRange(1, 600)
            timeout.setValue(30)
            form.addRow('比对阈值' if algorithm == p.ALGO_FACE else 'Top1 通过阈值', match)
            form.addRow('重复注册阈值', duplicate)
            if algorithm == p.ALGO_PALM:
                form.addRow('Top1-Top2 间隔', Q.QLabel('> 0.100（固定）'))
            if algorithm == p.ALGO_PALM:
                duplicate.setValue(.75)
            form.addRow('业务超时（秒）', timeout)
            self.business_params[algorithm] = SimpleNamespace(
                group=group, match_threshold=match, duplicate_threshold=duplicate,
                timeout_seconds=timeout)
            panel.layout().insertWidget(panel.layout().count() - 1, group)
        self.palm_samples = NoWheelSpinBox()
        self.palm_samples.setRange(1, 16)
        self.palm_samples.setValue(12)
        self.business_params[p.ALGO_PALM].group.layout().insertRow(2, '有效采样数', self.palm_samples)

        self._move_connection_to_header(panel)
        return self._build_left_layout(panel)

    def _build_manual_exposure_group(self):
        self.manual_exposure_group = Q.QGroupBox('GC0328 手动曝光')
        form = Q.QFormLayout(self.manual_exposure_group)
        self.manual_exposure_timer = QtCore.QTimer(self.manual_exposure_group)
        self.manual_exposure_timer.setSingleShot(True)
        self.manual_exposure_timer.setInterval(150)
        self.manual_exposure_timer.timeout.connect(self._flush_manual_exposure_change)
        self.manual_exposure_mode = Q.QCheckBox('启用手动曝光')
        self.manual_exposure_mode.setObjectName('manualExposureMode')
        self.manual_exposure_mode.setToolTip('启用后关闭五档自动调节和传感器 AEC；退出时恢复进入前的状态')
        self.manual_exposure_mode.toggled.connect(self._set_manual_exposure_mode)
        form.addRow(self.manual_exposure_mode)

        self.manual_exposure_status = Q.QLabel('先连接设备并打开预览')
        self.manual_exposure_status.setWordWrap(True)
        form.addRow('模式', self.manual_exposure_status)
        self.manual_exposure_fps = NoWheelComboBox()
        self.manual_exposure_fps.setToolTip('按设备支持的档位调节帧率；曝光行数按旧帧率／新帧率换算，上限随帧率更新')
        for fps in p.CAMERA_FPS_OPTIONS:
            self.manual_exposure_fps.addItem(f'{fps} fps', fps)
        self.manual_exposure_fps.currentIndexChanged.connect(self._apply_manual_exposure_fps)
        form.addRow('传感器帧率', self.manual_exposure_fps)
        self.manual_exposure_slider = Q.QSlider(QtCore.Qt.Horizontal)
        self.manual_exposure_slider.setObjectName('manualExposureSlider')
        self.manual_exposure_slider.setRange(1, 480)
        self.manual_exposure_slider.setPageStep(10)
        self.manual_exposure_slider.setToolTip('手动模式下写 P0:03/04，约下一帧生效')
        self.manual_exposure_input = NoWheelSpinBox()
        self.manual_exposure_input.setObjectName('manualExposureLines')
        self.manual_exposure_input.setRange(1, 480)
        self.manual_exposure_input.setSuffix(' 行')
        self.manual_exposure_input.setFixedWidth(96)
        self.manual_exposure_slider.valueChanged.connect(self.manual_exposure_input.setValue)
        self.manual_exposure_input.valueChanged.connect(self.manual_exposure_slider.setValue)
        self.manual_exposure_slider.valueChanged.connect(
            lambda value: self._queue_manual_exposure_change('lines', value))
        self.manual_exposure_slider.sliderReleased.connect(self._flush_manual_exposure_change)
        self.manual_exposure_input.editingFinished.connect(self._flush_manual_exposure_change)
        row = Q.QHBoxLayout()
        row.addWidget(self.manual_exposure_slider, 1)
        row.addWidget(self.manual_exposure_input)
        form.addRow('曝光行数', row)

        gain_labels = ((0x70, '全局增益 P0:70'),
                       (0x71, '前级增益 P0:71'),
                       (0x72, '后级增益 P0:72'))
        for register, label in gain_labels:
            slider = Q.QSlider(QtCore.Qt.Horizontal)
            slider.setRange(0, 0xff)
            slider.setPageStep(16)
            value = HexSpinBox()
            value.setRange(0, 0xff)
            value.setFixedWidth(96)
            slider.valueChanged.connect(value.setValue)
            value.valueChanged.connect(slider.setValue)
            slider.valueChanged.connect(
                lambda new_value, register=register:
                    self._queue_manual_exposure_change(register, new_value))
            slider.sliderReleased.connect(self._flush_manual_exposure_change)
            value.editingFinished.connect(self._flush_manual_exposure_change)
            gain_row = Q.QHBoxLayout()
            gain_row.addWidget(slider, 1)
            gain_row.addWidget(value)
            form.addRow(label, gain_row)
            self.manual_gain_registers[register] = SimpleNamespace(slider=slider, input=value)

        fixed_hint = Q.QLabel('启用手动曝光会关闭 AEC，可调曝光行数和 P0 增益；曝光改值约下一帧生效，较长曝光可能降低帧率。')
        fixed_hint.setWordWrap(True)
        form.addRow(fixed_hint)
        self.manual_exposure_actual = Q.QLabel('—')
        self.manual_exposure_actual.setToolTip('设备最近一次回读的实际曝光行数')
        form.addRow('实际曝光（最近回读）', self.manual_exposure_actual)
        self.manual_exposure_read = Q.QPushButton('从设备读取')
        self.manual_exposure_read.clicked.connect(self._read_manual_exposure)
        form.addRow(self.manual_exposure_read)
        self._update_manual_exposure_state()

    def _move_connection_to_header(self, panel):
        connection_group = next(
            (group for group in panel.findChildren(Q.QGroupBox)
             if group.title() == '设备连接'), None)
        if connection_group is None or self.header is None:
            return
        connection_layout = connection_group.layout()
        header_layout = self.header.layout()
        title = self.header.findChild(Q.QLabel, 'title')
        if title is not None:
            header_layout.removeWidget(title)
            title.hide()
        if self.connection is not None:
            header_layout.removeWidget(self.connection)

        toolbar = Q.QWidget(self.header)
        row = Q.QHBoxLayout(toolbar)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        for widget in (self.port, self.refresh_button, self.connect_button, self.disconnect_button):
            connection_layout.removeWidget(widget)
            widget.setParent(toolbar)
            row.addWidget(widget)
        self.port.setFixedWidth(132)
        if self.port.lineEdit() is not None:
            self.port.lineEdit().setTextMargins(6, 0, 4, 0)
            self.port.lineEdit().setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
            self.port.lineEdit().setCursorPosition(0)
        self.refresh_button.clicked.connect(
            lambda: QtCore.QTimer.singleShot(0, self._reset_port_edit_view))
        connection_layout.removeWidget(self.port_hint)
        self.port_hint.setParent(toolbar)
        self.port_hint.hide()
        self.port.setToolTip(self.port_hint.text())
        row.addWidget(self.connection)
        row.addStretch(1)
        header_layout.insertWidget(0, toolbar, 0, QtCore.Qt.AlignLeft)
        panel.layout().removeWidget(connection_group)
        connection_group.deleteLater()

    @staticmethod
    def _take_group(panel, title=None, widget=None):
        target = widget
        if target is None:
            target = next((group for group in panel.findChildren(Q.QGroupBox)
                           if group.title() == title), None)
        if target is not None:
            parent_layout = panel.layout()
            if parent_layout.indexOf(target) >= 0:
                parent_layout.removeWidget(target)
            target.setParent(None)
        return target

    def _build_left_layout(self, panel):
        capture_group = self.output.parentWidget()
        panel.layout().removeWidget(capture_group)
        capture_group.setParent(None)

        algorithm_page = Q.QWidget()
        algorithm_layout = Q.QVBoxLayout(algorithm_page)
        algorithm_layout.setContentsMargins(4, 4, 4, 4)
        versions = Q.QGroupBox('设备算法版本')
        version_form = Q.QFormLayout(versions)
        self.algorithm_version_labels = {}
        for name, title in (('face', '人脸'), ('palm', '掌静脉')):
            label = Q.QLabel('设备未连接')
            label.setWordWrap(True)
            label.setTextFormat(QtCore.Qt.PlainText)
            label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
            version_form.addRow(title, label)
            self.algorithm_version_labels[name] = label
        algorithm_layout.addWidget(versions)
        algorithm_groups = [
            self.mode,
            self._take_group(panel, title='算法调试'),
            self.params,
            self.ext2_params,
            self.face_config_actions,
            self.palm_params,
        ]
        for group in algorithm_groups:
            if group is not None:
                group.setParent(algorithm_page)
                algorithm_layout.addWidget(group)
        algorithm_layout.addStretch(1)

        business_page = Q.QWidget()
        business_layout = Q.QVBoxLayout(business_page)
        business_layout.setContentsMargins(4, 4, 4, 4)
        business_groups = [self.business_group]
        business_groups.extend(params.group for params in self.business_params.values())
        for group in business_groups:
            if group is not None:
                panel.layout().removeWidget(group)
                group.setParent(business_page)
                business_layout.addWidget(group)
        business_layout.addStretch(1)

        camera_page = Q.QWidget()
        camera_page.setMinimumWidth(431)
        camera_layout = Q.QVBoxLayout(camera_page)
        camera_layout.setContentsMargins(4, 4, 4, 4)
        camera_groups = [self.image_tuning_group, self.image_tuning_range_group, self.camera_preset_group, self.tuning_profile_group, self.camera_control_group,
                         self.camera_reg_group, self.light_group]
        for group in camera_groups:
            if group is not None:
                panel.layout().removeWidget(group)
                group.setParent(camera_page)
                if group is self.camera_reg_group:
                    group.setVisible(True)
                camera_layout.addWidget(group)
        camera_layout.addStretch(1)

        manual_page = Q.QWidget()
        manual_layout = Q.QVBoxLayout(manual_page)
        manual_layout.setContentsMargins(4, 4, 4, 4)
        self.manual_exposure_group.setParent(manual_page)
        manual_layout.addWidget(self.manual_exposure_group)
        manual_layout.addStretch(1)

        tabs = Q.QTabWidget()
        tabs.setObjectName('leftControlTabs')
        tabs.addTab(algorithm_page, '算法')
        tabs.addTab(business_page, '业务参数')
        tabs.addTab(camera_page, '摄像头调节')
        tabs.addTab(manual_page, '手动曝光')
        self.control_tabs = tabs

        tabs_scroll = Q.QScrollArea()
        tabs_scroll.setObjectName('leftControlTabsScroll')
        tabs_scroll.setWidgetResizable(True)
        tabs_scroll.setFrameShape(Q.QFrame.NoFrame)
        tabs_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        tabs_scroll.setWidget(tabs)

        shell = Q.QWidget()
        shell_layout = Q.QVBoxLayout(shell)
        shell_layout.setContentsMargins(0, 0, 0, 0)
        shell_layout.setSpacing(6)
        shell_layout.addWidget(capture_group, 0)
        shell_layout.addWidget(tabs_scroll, 1)
        return shell

    def _reset_port_edit_view(self):
        if self.port.lineEdit() is not None:
            self.port.lineEdit().setCursorPosition(0)

    def _manual_camera_allowed(self):
        return bool(self.client and not self.pending and self.image_tuning_enabled is False and
                    not (self.manual_exposure and self.manual_exposure.active))

    def _manual_exposure_supported(self):
        required = (p.CAP_CAMERA_CONTROLS | p.CAP_CAMERA_REGISTERS |
                    p.CAP_IMAGE_TUNING_CONTROL | p.CAP_FIXED_EXPOSURE)
        caps = self.camera_reg_caps
        return bool(self.client and self.client.capabilities & required == required and
                    caps and caps.slave_addr == 0x21 and caps.supports_format(0))

    def _update_manual_exposure_state(self):
        if self.manual_exposure_group is None:
            return
        session = self.manual_exposure
        ready = bool(self._manual_exposure_supported() and self.capturing and
                     not self.workflow and self.state in (0, 2))
        active = bool(session and session.active)
        self.manual_exposure_mode.setEnabled(bool(not self.pending and
                                                  (ready or (active and self.client))))
        self.manual_exposure_read.setEnabled(ready and not self.pending)
        writable = ready and active and not session.uncertain
        self.manual_exposure_slider.setEnabled(writable)
        self.manual_exposure_input.setEnabled(writable)
        self.manual_exposure_fps.setEnabled(writable and not self.pending)
        for control in self.manual_gain_registers.values():
            control.slider.setEnabled(writable)
            control.input.setEnabled(writable)
        if not active and not self.pending:
            if not self.client:
                self.manual_exposure_status.setText('先连接设备并打开预览')
            elif not self._manual_exposure_supported():
                self.manual_exposure_status.setText('当前固件不支持手动曝光所需的摄像头命令')
            elif not self.capturing:
                self.manual_exposure_status.setText('先打开预览')

    def _show_manual_exposure(self, state, preserve_local=False):
        self._manual_exposure_state = state
        fps_block = QtCore.QSignalBlocker(self.manual_exposure_fps)
        fps_index = self.manual_exposure_fps.findData(state.fps)
        if fps_index < 0:
            self.manual_exposure_fps.addItem(f'{state.fps} fps（设备当前配置）', state.fps)
            fps_index = self.manual_exposure_fps.count() - 1
        self.manual_exposure_fps.setCurrentIndex(fps_index)
        del fps_block
        slider_block = QtCore.QSignalBlocker(self.manual_exposure_slider)
        input_block = QtCore.QSignalBlocker(self.manual_exposure_input)
        self.manual_exposure_slider.setRange(1, state.max_lines)
        self.manual_exposure_input.setRange(1, state.max_lines)
        if not preserve_local or not (self.manual_exposure_slider.isSliderDown() or
                                      'lines' in self._manual_exposure_values):
            lines = state.actual_lines if state.aec_enabled else state.fixed_lines
            self.manual_exposure_slider.setValue(lines)
            self.manual_exposure_input.setValue(lines)
        del slider_block, input_block
        for register, value in ((0x70, state.global_gain), (0x71, state.pre_gain),
                                (0x72, state.post_gain)):
            control = self.manual_gain_registers[register]
            slider_block = QtCore.QSignalBlocker(control.slider)
            input_block = QtCore.QSignalBlocker(control.input)
            if not preserve_local or not (control.slider.isSliderDown() or
                                          register in self._manual_exposure_values):
                control.slider.setValue(value)
                control.input.setValue(value)
            del slider_block, input_block
        self.manual_exposure_actual.setText(f'{state.actual_lines} 行')
        mode = '手动调参' if self.manual_exposure and self.manual_exposure.active else '自动/观察'
        self.manual_exposure_status.setText(
            f'{mode} · {state.fps} fps · AEC {"开" if state.aec_enabled else "关"} · '
            f'场景自动调档 {"开" if state.tuning_enabled else "关"}')
        self._update_manual_exposure_state()

    def _manual_exposure_session(self):
        if self.manual_exposure is None or self.manual_exposure.client is not self.client:
            self.manual_exposure = ManualExposureSession(self.client)
        return self.manual_exposure

    def _set_manual_exposure_mode(self, enabled):
        session = self._manual_exposure_session() if self.client else None
        if (session is None or self.pending or
                (enabled and (not self._manual_exposure_supported() or not self.capturing or
                              self.workflow or self.state not in (0, 2))) or
                (not enabled and not session.active)):
            blocker = QtCore.QSignalBlocker(self.manual_exposure_mode)
            self.manual_exposure_mode.setChecked(bool(session and session.active))
            del blocker
            return
        self.manual_exposure_timer.stop()
        self._manual_exposure_values.clear()
        client = self.client

        def work():
            try:
                return (session.begin() if enabled else session.end()), None
            except Exception as exc:
                try:
                    state = session.read()
                except Exception:
                    state = None
                return state, str(exc)

        def done(result):
            if self.client is not client:
                return
            state, error = result
            blocker = QtCore.QSignalBlocker(self.manual_exposure_mode)
            self.manual_exposure_mode.setChecked(session.active)
            del blocker
            if state is not None:
                self._show_manual_exposure(state)
                self._set_image_tuning_ui(state.tuning_enabled)
            if error:
                self.manual_exposure_status.setText(f'手动曝光切换失败：{error}')
                self.log_event(self.manual_exposure_status.text())
            else:
                self.log_event('已启用手动曝光' if enabled else '已恢复进入前的曝光模式')
            self._update_camera_control_state()

        self.submit(work, done)

    def _read_manual_exposure(self):
        if not self._manual_exposure_supported() or not self.capturing or self.pending:
            return
        client = self.client
        session = self._manual_exposure_session()

        def done(state):
            if self.client is client:
                self._show_manual_exposure(state)
                self._set_image_tuning_ui(state.tuning_enabled)

        self.submit(session.read, done)

    def _queue_manual_exposure_change(self, key, value):
        session = self.manual_exposure
        if (not session or not session.active or session.uncertain or not self.client or
                not self.capturing):
            return
        if key != 'lines' and key not in self.manual_gain_registers:
            return
        self._manual_exposure_values[key] = value
        if not self.manual_exposure_timer.isActive():
            self.manual_exposure_timer.start()

    def _flush_manual_exposure_change(self):
        self.manual_exposure_timer.stop()
        if not self._manual_exposure_values:
            return
        session = self.manual_exposure
        if (not session or not session.active or session.uncertain or not self.client or
                not self.capturing):
            self._manual_exposure_values.clear()
            return
        if self.pending:
            self.manual_exposure_timer.start(60)
            return
        key = next(iter(self._manual_exposure_values))
        value = self._manual_exposure_values.pop(key)
        client = self.client

        def work():
            try:
                state = session.set_lines(value) if key == 'lines' else session.set_gain(key, value)
                return state, None
            except Exception as exc:
                try:
                    state = session.read()
                except Exception:
                    state = None
                return state, str(exc)

        def done(result):
            if self.client is not client:
                return
            state, error = result
            if state is not None:
                self._show_manual_exposure(state, preserve_local=not error)
            if error:
                self._manual_exposure_values.clear()
                self.manual_exposure_timer.stop()
                self.manual_exposure_status.setText(f'曝光参数写入失败：{error}')
                self.log_event(self.manual_exposure_status.text())
            self._update_camera_control_state()
            if self._manual_exposure_values and not error:
                self.manual_exposure_timer.start(0)

        self.submit(work, done)

    def _apply_manual_exposure_fps(self, _index):
        session = self.manual_exposure
        if (not session or not session.active or session.uncertain or not self.client or
                self.pending or not self.capturing):
            return
        client = self.client
        fps = self.manual_exposure_fps.currentData()
        if fps is None:
            return

        def work():
            try:
                return session.set_fps(fps), None
            except Exception as exc:
                try:
                    state = session.read()
                except Exception:
                    state = None
                return state, str(exc)

        def done(result):
            if self.client is not client:
                return
            state, error = result
            if state is not None:
                self._show_manual_exposure(state)
            if error:
                self.manual_exposure_status.setText(f'帧率设置失败：{error}')
                self.log_event(self.manual_exposure_status.text())
            else:
                self.log_event(f'传感器帧率已设置为 {fps} fps')
            self._update_camera_control_state()

        self.submit(work, done)

    def _tuning_profile_from_widgets(self):
        return tuple(widget.value() for widget in self.tuning_profile_values)

    def reset_tuning_profile(self):
        for widget, value in zip(self.tuning_profile_values, p.DEFAULT_TUNING_PROFILE):
            widget.setValue(value)
        self.tuning_profile_status.setText('已载入固件默认参考值；尚未写入设备')

    def read_tuning_profile(self):
        if not self.client or self.pending or not self.client.capabilities & p.CAP_TUNING_PROFILE:
            return
        client = self.client
        def work():
            return p.decode_tuning_profile(client.command(p.GET_TUNING_PROFILE))
        def done(values):
            for widget, value in zip(self.tuning_profile_values, values):
                widget.setValue(value)
            self.tuning_profile_status.setText('已从设备读取保存的九档曝光值')
            self.log_event('已读取设备九档自动曝光表')
        self.submit(work, done)

    def apply_tuning_profile(self):
        if not self.client or self.pending or not self.client.capabilities & p.CAP_TUNING_PROFILE:
            return
        values = self._tuning_profile_from_widgets()
        try:
            payload = p.encode_tuning_profile(values)
        except ValueError as exc:
            self.tuning_profile_status.setText(f'输入无效：{exc}')
            return
        client = self.client
        def work():
            return p.decode_tuning_profile(client.command(p.SET_TUNING_PROFILE, payload))
        def done(applied):
            for widget, value in zip(self.tuning_profile_values, applied):
                widget.setValue(value)
            self.tuning_profile_status.setText('设备已保存；当前档不变，新值在下次安全应用点生效')
            self.log_event('九档自动曝光表已保存到设备')
        self.submit(work, done)

    def _preset_fps_changed(self, _index):
        fps = self.camera_preset_widgets['fps'].currentData()
        if not fps:
            return
        exposure = self.camera_preset_widgets['exposure_lines']
        value = scale_exposure(exposure.value(), getattr(self, '_preset_fps', fps), fps)
        exposure.setRange(0, exposure_limit(fps))
        exposure.setValue(value)
        self._preset_fps = fps

    def _update_camera_control_state(self):
        ready = self.client is not None and self.pending is None
        if hasattr(self, 'algorithm_rotation'):
            rotation_ready = bool(ready and self.state in (0, 2) and not self.workflow and
                self.client.capabilities & p.CAP_ALGORITHM_ROTATION)
            self.algorithm_rotation.setEnabled(rotation_ready)
        manual = self._manual_camera_allowed()
        writable_controls = 0
        for control_id, widgets in self.camera_control_widgets.items():
            supported, writable = self.camera_control_runtime.get(control_id, (False, False))
            enabled = bool(manual and self.capturing and supported and writable)
            widgets.slider.setEnabled(enabled)
            widgets.input.setEnabled(enabled)
            writable_controls += int(supported and writable)
        if self.camera_control_group is not None:
            self.camera_control_read.setEnabled(bool(ready and self.camera_control_runtime))
            self.camera_control_apply.setEnabled(bool(manual and self.capturing and writable_controls))
            self.camera_control_reset.setEnabled(bool(manual and self.capturing and writable_controls))
        if self.tuning_profile_group is not None:
            supported = bool(ready and self.client.capabilities & p.CAP_TUNING_PROFILE)
            self.tuning_profile_read.setEnabled(supported)
            self.tuning_profile_apply.setEnabled(supported)
            self.tuning_profile_reset.setEnabled(bool(ready))
            for widget in self.tuning_profile_values:
                widget.setEnabled(bool(ready and self.client.capabilities & p.CAP_TUNING_PROFILE))
        if self.tuning_profile_group is not None:
            supported = bool(ready and self.client.capabilities & p.CAP_TUNING_PROFILE)
            self.tuning_profile_read.setEnabled(supported)
            self.tuning_profile_apply.setEnabled(supported)
            self.tuning_profile_reset.setEnabled(bool(ready))
            for widget in self.tuning_profile_values:
                widget.setEnabled(supported)
        if self.camera_preset_group is not None:
            self.camera_preset_apply.setEnabled(bool(
                manual and
                self.client.capabilities & p.CAP_CAMERA_REGISTERS and
                self.client.capabilities & p.CAP_CAMERA_MEASURE_WINDOW))
        if self.camera_preset_group is not None:
            self.camera_preset_read.setEnabled(bool(ready and self.capturing and self.camera_reg_caps and
                self.client.capabilities & p.CAP_CAMERA_MEASURE_WINDOW))
        for widget in self.camera_preset_widgets.values():
            widget.setEnabled(manual)
        reg_ready = bool(self.capturing and self.camera_reg_caps and not self.pending)
        if self.camera_reg_group is not None:
            self.camera_reg_group.setEnabled(bool(self.camera_reg_caps))
            self.camera_reg_read.setEnabled(reg_ready)
            self.camera_reg_file.setEnabled(reg_ready)
            self.camera_reg_write.setEnabled(reg_ready and manual)
            self.camera_reg_data.setEnabled(reg_ready and manual)
            for widget in self.camera_raw_widgets.values():
                enabled = bool(reg_ready and widget.register.text() != '--')
                widget.value.setEnabled(enabled and manual)
                widget.read.setEnabled(enabled)
                widget.write.setEnabled(enabled and manual)
        self._update_manual_exposure_state()
        self._sync_metering_ui()

    def _set_camera_reg_caps(self, caps):
        self.camera_reg_caps = caps
        self._clear_raw_overrides()
        if caps is None:
            self.camera_actual_exposure.setText('—')
            self.camera_reg_group.setVisible(False)
            self.camera_preset_group.setVisible(True)
            self._update_camera_control_state()
            return
        self.camera_reg_group.setVisible(True)
        self.camera_preset_group.setVisible(True)
        for index in range(self.camera_reg_format.count()):
            supported = caps.supports_format(self.camera_reg_format.itemData(index))
            self.camera_reg_format.model().item(index).setEnabled(supported)
        first_format = next((i for i in range(self.camera_reg_format.count())
                             if caps.supports_format(self.camera_reg_format.itemData(i))), None)
        if first_format is not None:
            self.camera_reg_format.setCurrentIndex(first_format)
        self.camera_reg_id.setValue(caps.slave_addr)
        self.camera_reg_page.setRange(0, caps.page_mask)
        raw = {control.control_id: control for control in caps.raw_controls if control.supported}
        for control_id, widget in self.camera_raw_widgets.items():
            control = raw.get(control_id)
            if control is None:
                widget.register.setText('--')
                continue
            widget.register.setText(f'P{control.page}:0x{control.register:02X}')
            widget.value.setRange(control.minimum, control.maximum)
            widget.value.setToolTip(f'原始寄存器值：0x{control.minimum:02X}..0x{control.maximum:02X}')
        self._update_camera_control_state()

    def _restore_workspace_sizes(self):
        """Keep the register-heavy left panel at its intended default width."""
        total = self.workspace.width()
        if total <= 0:
            return
        # Hidden tab pages contribute to QTabWidget's minimum width. Include
        # the vertical scrollbar even when it has not appeared on first show.
        scroll = self.control_tabs.parentWidget().parentWidget()
        scrollbar_width = scroll.style().pixelMetric(Q.QStyle.PM_ScrollBarExtent)
        left = max(440, self.control_tabs.minimumSizeHint().width() +
                   scrollbar_width + 2 * scroll.frameWidth())
        main_width = self.main_splitter.width()
        results_width = min(700, max(480, int(main_width * 0.36)))
        self.main_splitter.setSizes([max(1, main_width - results_width), results_width])
        workspace_width = self.workspace.width()
        self.workspace.setSizes([left, max(1, workspace_width - left)])

    def _refresh_camera_preset_list(self, selected=None):
        if self.camera_preset_select is None:
            return
        self.camera_preset_select.blockSignals(True)
        self.camera_preset_select.clear()
        for preset in self.camera_presets:
            self.camera_preset_select.addItem(preset.name)
        if self.camera_presets:
            index = selected if selected is not None else min(self.camera_preset_select.currentIndex(), len(self.camera_presets) - 1)
            self.camera_preset_select.setCurrentIndex(max(0, index))
        self.camera_preset_select.blockSignals(False)
        self._load_selected_camera_preset(self.camera_preset_select.currentIndex())

    def _set_camera_timing_caps(self, timing):
        combo = self.camera_preset_widgets['fps']
        requested = combo.currentData()
        self.camera_timing_caps = timing
        combo.blockSignals(True)
        combo.clear()
        if timing is not None:
            for item in timing['entries']:
                combo.addItem(f"目标 {item['fps']} fps（计算约 {item['actual_fps_x100'] / 100:.2f}）", item['fps'])
        else:
            for fps in p.CAMERA_FPS_OPTIONS:
                combo.addItem(f'{fps} fps', fps)
        if requested is not None:
            index = combo.findData(requested)
            if index < 0:
                suffix = '（当前设备不支持）' if timing is not None else ''
                combo.addItem(f'{requested} fps{suffix}', requested)
                index = combo.count() - 1
            combo.setCurrentIndex(index)
        combo.blockSignals(False)
        manual = self.manual_exposure_fps
        manual_requested = manual.currentData()
        manual_block = QtCore.QSignalBlocker(manual)
        manual.clear()
        if timing is not None:
            for item in timing['entries']:
                manual.addItem(f"{item['fps']} fps", item['fps'])
        else:
            for fps in p.CAMERA_FPS_OPTIONS:
                manual.addItem(f'{fps} fps', fps)
        if manual_requested is not None:
            index = manual.findData(manual_requested)
            if index >= 0:
                manual.setCurrentIndex(index)
        del manual_block

    def _load_selected_camera_preset(self, index):
        if not self.camera_presets or not 0 <= index < len(self.camera_presets):
            return
        preset = self.camera_presets[index]
        self._preset_fps = preset.fps
        self.camera_preset_widgets['fps'].blockSignals(True)
        self.camera_preset_widgets['exposure_lines'].setRange(0, exposure_limit(preset.fps))
        for key, widget in self.camera_preset_widgets.items():
            value = getattr(preset, key)
            if isinstance(widget, Q.QComboBox):
                index = widget.findData(value)
                if index < 0:
                    widget.addItem(f'{value} fps（当前设备不支持）', value)
                    index = widget.count() - 1
                widget.setCurrentIndex(index)
            elif isinstance(widget, Q.QCheckBox):
                widget.setChecked(value)
            else:
                widget.setValue(value)
        self.camera_preset_widgets['fps'].blockSignals(False)

    def _camera_preset_from_widgets(self):
        values = {key: (widget.currentData() if isinstance(widget, Q.QComboBox)
                        else widget.isChecked() if isinstance(widget, Q.QCheckBox)
                        else widget.value())
                  for key, widget in self.camera_preset_widgets.items()}
        index = self.camera_preset_select.currentIndex()
        name = self.camera_presets[index].name if 0 <= index < len(self.camera_presets) else 'GC0328 预设'
        return CameraPreset(name=name, **values).validate()

    def _save_camera_preset_store(self):
        self.camera_preset_store.save(self.camera_presets)

    def save_camera_preset(self):
        try:
            preset = self._camera_preset_from_widgets()
            index = self.camera_preset_select.currentIndex()
            self.camera_presets[index] = preset
            self._save_camera_preset_store()
            self._refresh_camera_preset_list(index)
            self.log_event(f'已保存摄像头预设：{preset.name}')
        except (OSError, ValueError, TypeError) as exc:
            self.log_event(f'摄像头预设保存失败：{exc}')

    def new_camera_preset(self):
        name, accepted = Q.QInputDialog.getText(self, '新建摄像头预设', '名称', text='GC0328 新预设')
        if not accepted or not name.strip():
            return
        preset = CameraPreset(name.strip())
        self.camera_presets.append(preset)
        try:
            self._save_camera_preset_store()
        except OSError as exc:
            self.log_event(f'摄像头预设保存失败：{exc}')
        self._refresh_camera_preset_list(len(self.camera_presets) - 1)

    def delete_camera_preset(self):
        if len(self.camera_presets) <= 1:
            self.log_event('至少需要保留一组摄像头预设')
            return
        index = self.camera_preset_select.currentIndex()
        if 0 <= index < len(self.camera_presets):
            self.camera_presets.pop(index)
            try:
                self._save_camera_preset_store()
            except OSError as exc:
                self.log_event(f'摄像头预设保存失败：{exc}')
            self._refresh_camera_preset_list(max(0, index - 1))

    def import_camera_presets(self):
        path, _ = Q.QFileDialog.getOpenFileName(self, '导入摄像头预设', '', 'JSON (*.json)')
        if not path:
            return
        try:
            imported = PresetStore(path).load()
            self.camera_presets = imported
            self._save_camera_preset_store()
            self._refresh_camera_preset_list(0)
            self.log_event(f'已导入 {len(imported)} 组摄像头预设')
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            self.log_event(f'摄像头预设文件无效：{exc}')

    def export_camera_presets(self):
        path, _ = Q.QFileDialog.getSaveFileName(self, '导出摄像头预设', 'gc0328-camera-presets.json', 'JSON (*.json)')
        if not path:
            return
        try:
            PresetStore(path).save(self.camera_presets)
            self.log_event(f'已导出 {len(self.camera_presets)} 组摄像头预设')
        except (OSError, ValueError, TypeError) as exc:
            self.log_event(f'摄像头预设导出失败：{exc}')

    def read_camera_preset(self):
        if (not self.client or self.pending or not self.capturing or not self.camera_reg_caps or
                not self.client.capabilities & p.CAP_CAMERA_MEASURE_WINDOW):
            return
        client = self.client
        self.camera_actual_exposure.setText('—')
        def work():
            from .camera_presets import read_device_values, read_actual_exposure
            return read_device_values(client), read_actual_exposure(client)
        def done(result):
            if self.client is not client:
                return
            values, actual_exposure = result
            self.camera_actual_exposure.setText(f'{actual_exposure} 行')
            # Keep explicit device readback; do not rescale it on fps signals.
            self.camera_preset_widgets['fps'].blockSignals(True)
            self._preset_fps = values['fps']
            for key, value in values.items():
                widget = self.camera_preset_widgets[key]
                if isinstance(widget, Q.QComboBox):
                    index = widget.findData(value)
                    if index < 0:
                        widget.addItem(f'{value} fps（设备当前配置）', value)
                        index = widget.count() - 1
                    widget.setCurrentIndex(index)
                elif isinstance(widget, Q.QCheckBox):
                    widget.setChecked(value)
                else:
                    # Preserve raw configuration even if it exceeds the preset limit.
                    widget.setRange(0, 4095 if key == 'exposure_lines' else 255)
                    widget.setValue(value)
            self.camera_preset_widgets['fps'].blockSignals(False)
            self.log_event(f'已读取设备当前寄存器及 P1 曝光配置，P0 实际曝光 {actual_exposure} 行；帧率为设备配置值，非实测；尚未保存预设')
        self.submit(work, done)

    def apply_camera_preset(self):
        if not self._manual_camera_allowed():
            return
        if (not self.client or self.pending or not self.camera_reg_caps or
                not self.client.capabilities & p.CAP_CAMERA_MEASURE_WINDOW):
            return
        if self.workflow or self.state not in (0, 2):
            self.log_event('请在算法停止时应用摄像头预设')
            return
        try:
            preset = self._camera_preset_from_widgets()
        except ValueError as exc:
            self.log_event(str(exc))
            return
        if self.camera_timing_caps is not None and preset.fps not in {
                item['fps'] for item in self.camera_timing_caps['entries']}:
            self.log_event(f'设备不支持预设帧率 {preset.fps} fps，请重新选择设备档位')
            return
        client = self.client
        start_needed = not self.capturing
        def raw_write(page, register, value):
            payload = p.encode_camera_register_request(0, p.REG_TIMING_IMMEDIATE, 0x21, page, register, value)
            data = client.command(p.CAMERA_REG_WRITE, payload)
            _, _, _, actual_page, actual_register, actual = p.parse_camera_register_response(data)
            if (actual_page, actual_register, actual) != (page, register, value):
                raise RuntimeError(f'寄存器读回不一致 P{page}:0x{register:02X}')
        def work():
            if start_needed:
                client.command(p.SUBSCRIBE, struct.pack('<I', 1))
                client.command(p.CAMERA_START)
            client.command(p.SET_CAMERA_FPS, p.encode_camera_fps(preset.fps))
            for page, register, value in preset.register_operations():
                raw_write(page, register, value)
            client.command(p.SET_CAMERA_CONTROL, p.encode_camera_control(p.CAMERA_EXPOSURE, preset.exposure_lines))
            from .camera_presets import read_configured_exposure
            configured_exposure = read_configured_exposure(client)
            if configured_exposure != preset.exposure_lines:
                raise RuntimeError(f'曝光配置校验失败：请求 {preset.exposure_lines}，读回 {configured_exposure}')
            controls = p.parse_camera_controls(client.command(p.GET_CAMERA_CONTROLS))
            fps = p.decode_camera_fps(client.command(p.GET_CAMERA_FPS))
            status = struct.unpack('<5I', client.command(p.STATUS))
            camera = bool(struct.unpack('<I', client.command(p.CAMERA_STATUS))[0])
            return controls, fps, configured_exposure, status, camera
        def done(value):
            if self.client is not client:
                return
            controls, fps, configured_exposure, status, self.capturing = value
            self.state = status[0]
            self.minimum_session = status[1]
            self._set_camera_control_values(controls)
            self.clear_frames()
            self.log_event(f'预设“{preset.name}”已应用：曝光配置读回 {configured_exposure}，{fps} fps')
        self.submit(work, done)

    def _clear_raw_overrides(self):
        self.camera_raw_overrides.clear()
        for widget in self.camera_raw_widgets.values():
            if widget.register.text() != '--':
                widget.value.setToolTip('原始寄存器值')

    def _camera_register_command(self, message_id, payload, done):
        if message_id == p.CAMERA_REG_WRITE and not self._manual_camera_allowed():
            return
        if not self.client or self.pending or not self.capturing or not self.camera_reg_caps:
            return
        client = self.client
        scroll_bar = self.control_panel.verticalScrollBar()
        scroll_value = scroll_bar.value()
        def work():
            data = client.command(message_id, payload)
            status = struct.unpack('<5I', client.command(p.STATUS))
            camera = bool(struct.unpack('<I', client.command(p.CAMERA_STATUS))[0])
            return data, status, camera
        def finish(value):
            if self.client is not client:
                return
            data, status, self.capturing = value
            self.state = status[0]
            self.minimum_session = status[1]
            self._update_camera_control_state()
            done(data)
            # Updating a bottom-row spin box can make Qt reveal the focused
            # editor. Restore the user's position after that focus pass.
            QtCore.QTimer.singleShot(0, lambda: scroll_bar.setValue(scroll_value))
            self.log_event(f'寄存器操作完成 · 0x{message_id:04x}')
        self.submit(work, finish)

    def _camera_register_payload(self, register, value=0, page=None):
        return p.encode_camera_register_request(
            self.camera_reg_format.currentData(), self.camera_reg_timing.currentData(),
            self.camera_reg_id.value(), self.camera_reg_page.value() if page is None else page,
            register, value)

    def _apply_camera_register_response(self, data):
        format_id, timing, slave_addr, page, register, value = p.parse_camera_register_response(data)
        if format_id != self.camera_reg_format.currentData() or timing != p.REG_TIMING_IMMEDIATE:
            raise ValueError('摄像头寄存器响应格式错误')
        self.camera_reg_id.setValue(slave_addr)
        self.camera_reg_page.setValue(page)
        self.camera_reg_addr.setValue(register)
        self.camera_reg_data.setValue(value)
        return page, register, value

    def read_camera_register(self):
        register = self.camera_reg_addr.value()
        self._camera_register_command(
            p.CAMERA_REG_READ, self._camera_register_payload(register),
            lambda data: self._apply_camera_register_response(data))

    def write_camera_register(self):
        if not self._manual_camera_allowed():
            return
        register = self.camera_reg_addr.value()
        value = self.camera_reg_data.value()
        self._camera_register_command(
            p.CAMERA_REG_WRITE, self._camera_register_payload(register, value),
            lambda data: self._apply_camera_register_response(data))

    def camera_register_file_io(self):
        if not self.client or self.pending or not self.capturing or not self.camera_reg_caps:
            return
        choice, accepted = Q.QInputDialog.getItem(
            self, '寄存器文件读写', '操作', (('导入并写入设备', '读取原始参数并导出') if self._manual_camera_allowed()
             else ('读取原始参数并导出',)), 0, False)
        if not accepted:
            return
        if choice == '导入并写入设备':
            if not self._manual_camera_allowed():
                return
            path, _ = Q.QFileDialog.getOpenFileName(self, '导入寄存器文件', '', 'JSON (*.json)')
            if not path:
                return
            try:
                document = json.loads(Path(path).read_text(encoding='utf-8'))
                operations = document.get('operations', document) if isinstance(document, dict) else document
                if not isinstance(operations, list) or not operations:
                    raise ValueError('寄存器文件必须包含非空 operations 列表')
                format_value = document.get('format', 0) if isinstance(document, dict) else 0
                if isinstance(format_value, str):
                    format_id = (p.REG_FORMAT_NAMES.index(format_value)
                                 if format_value in p.REG_FORMAT_NAMES else int(format_value, 0))
                else:
                    format_id = int(format_value)
                address_value = document.get('address', self.camera_reg_id.value()) if isinstance(document, dict) else self.camera_reg_id.value()
                slave_addr = int(address_value, 0) if isinstance(address_value, str) else int(address_value)
                if not self.camera_reg_caps.supports_format(format_id) or slave_addr != self.camera_reg_caps.slave_addr:
                    raise ValueError('寄存器文件格式或设备地址不受当前固件支持')
                writes = []
                for item in operations:
                    if not isinstance(item, dict) or item.get('op', 'write') != 'write':
                        raise ValueError('文件仅支持 op=write 的操作')
                    parse = lambda key, default=0: int(item.get(key, default), 0) if isinstance(item.get(key, default), str) else int(item.get(key, default))
                    page, register, value = parse('page'), parse('register'), parse('value')
                    writes.append(p.encode_camera_register_request(
                        format_id, p.REG_TIMING_IMMEDIATE, slave_addr, page, register, value))
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
                self.log_event(f'寄存器文件无效：{exc}')
                return
            client = self.client
            def work():
                for index, payload in enumerate(writes, 1):
                    try:
                        client.command(p.CAMERA_REG_WRITE, payload)
                    except Exception as exc:
                        raise RuntimeError(f'第 {index} 条写入失败：{exc}') from exc
                return len(writes)
            if not self._manual_camera_allowed():
                return
            self.submit(work, lambda count: self.log_event(f'寄存器文件写入完成：{count} 条'))
            return
        path, _ = Q.QFileDialog.getSaveFileName(self, '导出寄存器文件', 'camera-registers.json', 'JSON (*.json)')
        if not path:
            return
        controls = [control for control in self.camera_reg_caps.raw_controls if control.supported]
        client = self.client
        format_id = self.camera_reg_format.currentData()
        address = self.camera_reg_id.value()
        def work():
            operations = []
            for control in controls:
                payload = p.encode_camera_register_request(
                    format_id, p.REG_TIMING_IMMEDIATE, address, control.page, control.register)
                data = client.command(p.CAMERA_REG_READ, payload)
                _, _, _, page, register, value = p.parse_camera_register_response(data)
                operations.append({'op': 'write', 'page': f'0x{page:X}',
                                    'register': f'0x{register:02X}', 'value': f'0x{value:02X}'})
            document = {'format': format_id, 'address': f'0x{address:02X}', 'operations': operations}
            Path(path).write_text(json.dumps(document, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            return len(operations)
        self.submit(work, lambda count: self.log_event(f'寄存器文件导出完成：{count} 条'))

    def _set_camera_control_values(self, controls):
        self.camera_control_runtime.clear()
        self.camera_control_defaults.clear()
        for control in controls:
            self.camera_control_runtime[control.control_id] = (
                control.supported, control.runtime_writable)
            self.camera_control_defaults[control.control_id] = control.default
            widgets = self.camera_control_widgets.get(control.control_id)
            if widgets is None:
                continue
            widgets.slider.setRange(control.minimum, control.maximum)
            widgets.slider.setSingleStep(control.step)
            widgets.slider.setPageStep(max(control.step, control.step * 5))
            widgets.input.setRange(control.minimum, control.maximum)
            widgets.input.setSingleStep(control.step)
            widgets.slider.blockSignals(True)
            widgets.input.blockSignals(True)
            widgets.slider.setValue(control.current)
            widgets.input.setValue(control.current)
            widgets.input.blockSignals(False)
            widgets.slider.blockSignals(False)
        if self.camera_control_group is not None:
            self.camera_control_group.setVisible(bool(controls))
        self._update_camera_control_state()

    def read_camera_controls(self):
        self.command(p.GET_CAMERA_CONTROLS)

    def reset_camera_controls(self):
        if not self._manual_camera_allowed():
            return
        if not self.client or self.pending:
            return
        for control_id, default in self.camera_control_defaults.items():
            widgets = self.camera_control_widgets.get(control_id)
            if widgets is None:
                continue
            widgets.slider.blockSignals(True)
            widgets.input.blockSignals(True)
            widgets.slider.setValue(default)
            widgets.input.setValue(default)
            widgets.input.blockSignals(False)
            widgets.slider.blockSignals(False)
        self.apply_camera_controls()

    def apply_camera_controls(self):
        if not self._manual_camera_allowed():
            return
        if not self.client or self.pending:
            return
        values = []
        for control_id, widgets in self.camera_control_widgets.items():
            supported, writable = self.camera_control_runtime.get(control_id, (False, False))
            if supported and writable:
                values.append((control_id, widgets.input.value()))
        if not values:
            return
        client = self.client

        def work():
            for control_id, value in values:
                client.command(p.SET_CAMERA_CONTROL,
                               p.encode_camera_control(control_id, value))
            data = client.command(p.GET_CAMERA_CONTROLS)
            status = struct.unpack('<5I', client.command(p.STATUS))
            camera = bool(struct.unpack('<I', client.command(p.CAMERA_STATUS))[0])
            return data, status, camera

        def done(value):
            if self.client is not client:
                return
            data, status, self.capturing = value
            self.state = status[0]
            self.minimum_session = status[1]
            self._set_camera_control_values(p.parse_camera_controls(data))
            self._clear_raw_overrides()
            self.log_event('摄像头参数已全部写入，并已读回设备生效值')

        self.submit(work, done)

    def _selected_algorithm_supported(self, algorithm=None):
        target = self.algorithm if algorithm is None else algorithm
        if target == p.ALGO_PALM and not (
                self.client and self.client.capabilities & p.CAP_PALM):
            self.log_event('设备不支持掌静脉')
            return False
        if target == p.ALGO_BOTH and not (
                self.client and self.client.capabilities & p.CAP_BIO_BOTH and
                self.client.capabilities & p.CAP_PALM):
            self.log_event('设备不支持人脸 + 掌静脉')
            return False
        return True

    def _reset_dual_state(self):
        was_dual = bool(self.dual_active_lanes or self._dual_overlay_boxes or
                        (self.workflow and getattr(self.workflow, 'dual', False)))
        self.dual_active_lanes = 0
        self.dual_waiting_lanes = 0
        self.dual_frame_results.clear()
        self.dual_business_results.clear()
        self.dual_lane_business.clear()
        self.dual_lane_results.clear()
        self.dual_released.clear()
        self.dual_last_frame = None
        self._dual_overlay_boxes = ()
        if was_dual and hasattr(self, 'preview'):
            self.preview.face_box = None
            self._sync_metering_ui()
            self.preview.update()
        self._refresh_dual_cards()

    def _dual_active(self):
        return bool(self.workflow and getattr(self.workflow, 'dual', False) and
                    self.dual_active_lanes)

    def _dual_latest_business(self, lane):
        matches = [result for (request, algorithm), result in self.dual_lane_business.items()
                   if algorithm == lane]
        return max(matches, key=lambda result: (result['request'], result['session'],
                                                result['frame'])) if matches else None

    def _refresh_dual_cards(self):
        if not self.dual_cards:
            return
        for lane, (_card, labels) in self.dual_cards.items():
            raw = self.dual_lane_results.get(lane)
            business = self._dual_latest_business(lane)
            name = '人脸' if lane == p.ALGO_FACE else '掌静脉'
            if business:
                outcome = business['outcome_name']
                status = {'running': '处理中', 'commit': '提交中', 'idle': '等待帧'}.get(
                    outcome, {'recognized': '识别成功', 'saved': '注册成功',
                              'timeout': '超时', 'cancelled': '已取消',
                              'failed': '失败'}.get(outcome, outcome))
                if business['error']:
                    status += ' · 设备错误'
            else:
                status = '等待业务事件'
            if lane in (p.ALGO_FACE, p.ALGO_PALM) and not self.dual_active_lanes and \
                    self.workflow and getattr(self.workflow, 'dual', False) and raw:
                status = '已结束'
            labels['status'].setText(f'{name} · {status}')
            if raw is None:
                for key in ('detect', 'quality', 'scores', 'margin', 'identity'):
                    labels[key].setText('--')
                continue
            if lane == p.ALGO_FACE:
                labels['detect'].setText(('检测到人脸' if raw['has_face'] else '未检测到人脸') +
                                         f" · {raw['face_score']:.3f}")
                labels['quality'].setText(('活体通过' if raw['is_live'] else '活体未通过') +
                                          f" · 状态 {raw['live_status']} · 跟踪 {raw['track_id']}")
                labels['scores'].setText(f"分数 {raw['score']:.3f} · ID {raw['id']}" if raw['id'] else
                                         f"分数 {raw['score']:.3f}")
                labels['margin'].setText(f"匹配 {'是' if raw['matched'] else '否'}")
            else:
                labels['detect'].setText(('检测到手掌' if raw['has_palm'] else '未检测到手掌') +
                                         f" · {raw['score']:.3f}")
                quality = raw.get('quality_score')
                side = p.PALM_HAND_NAMES.get(raw.get('hand_side', 0), '手别未知')
                labels['quality'].setText((f'{quality:.3f}' if quality is not None else '--') +
                                          f' · {side} · 特征 {raw["feature_count"]}')
                if raw.get('comparison_valid'):
                    text = f"Top1 {raw['compare_score']:.3f}"
                    if 'second_score' in raw:
                        text += f" · Top2 {raw['second_score']:.3f}"
                    labels['scores'].setText(text + f" · 候选 ID {raw['candidate_id']}")
                    labels['margin'].setText(f"{raw['margin']:.3f}" if 'margin' in raw else '--')
                else:
                    labels['scores'].setText('无有效比对分数')
                    labels['margin'].setText('--')
            labels['identity'].setText(str(business['identity']) if business and business['identity'] else '待确认')

    def _dual_frame_progress(self, session, frame, expected_lanes):
        mask = 0
        for lane in (p.ALGO_FACE, p.ALGO_PALM):
            if (session, frame, lane) in self.dual_frame_results:
                mask |= lane
        self.dual_waiting_lanes = expected_lanes & ~mask
        if not expected_lanes or mask & expected_lanes != expected_lanes:
            return
        frame_id = (session, frame)
        if frame_id in self.dual_released:
            return
        if self.dual_last_frame is not None and frame_id <= self.dual_last_frame:
            # A late completion for an older frame must not release the
            # current frame's credit a second time.
            return
        image_key = next((key for key in self.images if key[:2] == frame_id), None)
        if self._face_first_continuous() and image_key is None:
            return
        self.dual_released.add(frame_id)
        self.dual_last_frame = frame_id
        self.frame_requested = False
        if len(self.dual_released) > 64:
            for old_frame in sorted(self.dual_released)[:-32]:
                self.dual_released.discard(old_frame)
        if len(self.dual_frame_results) > 64:
            for old_key in sorted(self.dual_frame_results)[:-32]:
                del self.dual_frame_results[old_key]
        if image_key is not None:
            self._render_dual_frame(image_key)

    def _render_dual_frame(self, key):
        return self._render_dual_frame_impl(key)

    def _render_dual_frame_impl(self, key):
        session, frame, is_static = key
        if key not in self.images:
            return
        if session < self.minimum_session:
            return
        if self.last_key is not None and (session, frame) <= self.last_key[:2]:
            return
        gray = self.images[key]
        face = self.dual_frame_results.get((session, frame, p.ALGO_FACE))
        palm = self.dual_frame_results.get((session, frame, p.ALGO_PALM))
        unified = self._face_first_unified()
        self.last_key, self.gray = key, gray
        self.frame_requested = False
        self.last_result = (palm if (unified and palm and not (face and face.get('has_face')))
                            else (face or palm))
        self.preview.image = QtGui.QImage(gray, self.width, self.height, self.width,
                                          QtGui.QImage.Format_Grayscale8).copy()
        face_success = bool(face and face.get('matched'))
        face_box = None
        if face and face.get('has_face') and face['w'] > 0 and face['h'] > 0:
            face_box = (QtCore.QRectF(face['x'], face['y'], face['w'], face['h']),
                        QtGui.QColor('#80d6a7' if face_success else '#ffcc66'),
                        face['face_score'], '人脸')
        boxes = ()
        if palm and palm.get('has_palm') and palm['w'] > 0 and palm['h'] > 0:
            palm_success = bool(palm.get('comparison_valid') and palm.get('matched'))
            boxes = ((QtCore.QRectF(palm['x'], palm['y'], palm['w'], palm['h']),
                      QtGui.QColor('#42d9e8' if palm_success else '#bf7cff'),
                      QtCore.Qt.SolidLine, f"掌静脉 {palm['score']:.3f}", True),)
        palm_only = bool(unified and palm and palm.get('has_palm') and not face_box)
        self.preview.object_label = '掌静脉' if palm_only else '人脸'
        self.preview.face_box = face_box
        self._dual_overlay_boxes = boxes
        self._sync_metering_ui()
        labels = self.result_labels
        if unified:
            prefix = '掌静脉优先' if self._palm_first_unified() else '人脸优先'
            if palm and palm.get('has_palm'):
                labels['mode'].setText(f'{prefix} · 掌静脉')
            elif face and face.get('has_face'):
                labels['mode'].setText(f'{prefix} · 人脸')
            else:
                labels['mode'].setText(f'{prefix} · 无目标')
        else:
            labels['mode'].setText('双路 · 同帧结果')
        labels['frame'].setText(f'{session} / {frame}')
        if not unified and face is not None:
            labels['face'].setText('检测到人脸' if face['has_face'] else '未检测到人脸')
            labels['bbox'].setText(f"{face['x']}, {face['y']}, {face['w']}, {face['h']}")
            labels['scores'].setText(f"检测 {face['face_score']:.3f}")
        if unified:
            if palm_only:
                labels['face'].setText('检测到手掌')
                labels['bbox'].setText(f"{palm['x']}, {palm['y']}, {palm['w']}, {palm['h']}")
                labels['scores'].setText(f"掌静脉检测 {palm['score']:.3f}")
                labels['track'].setText(f"特征 {palm['feature_count']} 维")
                labels['live'].setText('不支持')
                labels['pose'].setText('不支持')
                labels['paper_attack'].setText('--')
                labels['filters'].setText(
                    ('完整性通过' if palm['fully_visible'] else
                     '关键点面积不足' if palm['area_ratio'] < palm['minimum_area_ratio'] else '关键点贴边或越界')
                    if 'fully_visible' in palm else '--')
                side_names = {0: '未知，请调整手掌角度', 1: '左手', 2: '右手'}
                labels['palm_hand'].setText(side_names.get(palm.get('hand_side', 0), '未知') +
                    f" · 关键点可靠度 {palm.get('hand_side_score', 0):.3f}")
                quality = palm.get('quality_score')
                labels['palm_quality'].setText((f'{quality:.3f}' if quality is not None else '--') +
                    (f" · 面积 {palm['area_ratio']:.1%} / 要求 {palm['minimum_area_ratio']:.1%}" if 'area_ratio' in palm else ''))
                keypoints = palm.get('keypoints')
                if keypoints:
                    labels['palm_keypoints'].setText(' · '.join(
                        f"{index + 1}: ({point['x']}, {point['y']}) · {point['score']:.2f} · 可见 {point['visible']:.2f}"
                        for index, point in enumerate(keypoints)))
                else:
                    labels['palm_keypoints'].setText('固件未上报关键点')
                self._update_palm_frame_compare(palm, (session, frame), frame_matched=False)
                if not self.workflow:
                    labels['identity'].setText('由业务事件确认')
                    labels['recognized'].setText('未发起业务')
            elif face and face.get('has_face'):
                labels['face'].setText('检测到人脸')
                labels['bbox'].setText(f"{face['x']}, {face['y']}, {face['w']}, {face['h']}")
                labels['scores'].setText(
                    f"人脸 {face['face_score']:.3f}\n比对 {face['score']:.3f}\n"
                    f"真人 {face['real']:.3f} / 假人 {face['fake']:.3f}")
                labels['live'].setText('通过' if face['live_status'] == 1 else '未通过')
                labels['pose'].setText(f"Yaw {face['yaw']:.1f}\nPitch {face['pitch']:.1f} / Roll {face['roll']:.1f}")
                labels['track'].setText(f"{face['track_id']} · 有效特征 {face['feature_valid']} · {face['feature_dim']} 维")
                labels['identity'].setText(str(face['id']) if face['matched'] else '未匹配')
                labels['palm_hand'].setText('--')
                labels['palm_quality'].setText('--')
                labels['palm_keypoints'].setText('--')
                if not self.workflow:
                    labels['palm_compare'].setText('--')
            else:
                labels['face'].setText('未检测到人脸 / 手掌')
                labels['bbox'].setText('--')
                labels['scores'].setText('--')
                labels['live'].setText('--')
                labels['pose'].setText('--')
                labels['track'].setText('--')
                labels['filters'].setText('--')
                labels['palm_hand'].setText('--')
                labels['palm_quality'].setText('--')
                labels['palm_keypoints'].setText('--')
                if not self.workflow:
                    labels['palm_compare'].setText('--')
            self.display_scene((session, frame))
        self.preview.update()
        self._refresh_dual_cards()

    def _handle_dual_business(self, result, paper_attack):
        lane = result['algorithm']
        name = '人脸' if lane == p.ALGO_FACE else '掌静脉'
        face_first = bool(self.client and self.client.capabilities & p.CAP_BIO_FACE_FIRST_PALM)
        self.active_business_request = result['request']
        self.recording_session = self.minimum_session = result['session']
        self.last_business = result
        self.workflow.stage = result['stage']
        self.dual_business_results[(result['session'], result['frame'], lane)] = result
        self.dual_lane_business[(result['request'], lane)] = result
        if self.recorder:
            self.recorder.add(dict(event='business', **{**result, 'algorithm': lane}))
        outcome = result['outcome_name']
        self.update_palm_comparison(result)
        self._refresh_dual_cards()
        if outcome in ('idle', 'commit'):
            return
        if outcome == 'running':
            palm_first = self._palm_first_unified()
            priority_label = '掌静脉优先' if palm_first else '人脸优先'
            guide = (('掌静脉优先，无手掌时人脸接手' if palm_first else '人脸优先，无人脸时掌静脉接手') if face_first else '请保持人脸与手掌同时入镜') \
                if result['action'] == 2 else (f'{priority_label}处理中' if face_first else '双路处理中')
            if result['events'] & 4:
                guide = '非活体'
                self.notices.show_notice('fake', f'{name}非活体', 'danger')
            elif paper_attack:
                guide = '纸张攻击'
                self.notices.show_notice('abnormal', f'{name}纸张攻击', 'danger')
            self.notices.show_notice('recognize', guide)
            self.flow_status.setText(
                f"{priority_label if face_first else '双路识别'} · {name}处理中 · 已处理 {result['frames']} 帧 · "
                f"确认 {result['confirms']}")
            return
        status = result['template_status']
        text = {'recognized': f'{name}识别通过 ID {result["identity"]}',
                'saved': f'{name}注册成功 ID {result["identity"]}',
                'timeout': f'{name}执行超时',
                'cancelled': f'{name}已取消'}.get(outcome,
                f'{name}失败（{status}）')
        if paper_attack:
            text = f'{name}纸张攻击'
        elif outcome == 'failed' and result.get('palm_reason'):
            reason = result['palm_reason']
            text = p.PALM_REASONS[reason] if reason < len(p.PALM_REASONS) else text
        error = bool(result['error'])
        if lane == p.ALGO_PALM and outcome == 'recognized' and not error:
            self.result_labels['recognized'].setText('已通过')
            self.result_labels['identity'].setText(str(result['identity']))
            if self._dual_overlay_boxes:
                self._dual_overlay_boxes = tuple(
                    (rect, QtGui.QColor('#80d6a7'), style, label, *rest)
                    for rect, _, style, label, *rest in self._dual_overlay_boxes)
                self._sync_metering_ui()
        self.dual_active_lanes &= ~lane
        self.dual_waiting_lanes &= ~lane
        self._refresh_dual_cards()
        if error:
            self.log_event(f'{name}引擎错误，结束双路会话')
        if error or outcome in ('cancelled', 'timeout') or (face_first and outcome == 'recognized') or not self.dual_active_lanes:
            self._finish_dual_workflow(result, text, error)
            return
        tone = 'success' if outcome == 'recognized' else 'warning'
        self.notices.show_notice('recognize', text + '，另一路继续', tone)
        self.flow_status.setText(
            text + ' · 另一路继续 · ' +
            ('掌静脉处理中' if lane == p.ALGO_FACE else '人脸处理中'))

    def _finish_dual_workflow(self, result, text, error):
        face_first = bool(self.client and self.client.capabilities & p.CAP_BIO_FACE_FIRST_PALM)
        terminal = [self._dual_latest_business(p.ALGO_FACE),
                    self._dual_latest_business(p.ALGO_PALM)]
        recognized = [item for item in terminal if item and item['outcome_name'] == 'recognized']
        if self.recorder:
            self.recorder.metadata.update(outcome=result['outcome_name'], terminal=result)
        resume_preview = bool(getattr(self.workflow, 'resume_preview', False))
        self.finish_recording(not error and not any(
            item and item['template_status'] in (2, 6) for item in terminal))
        self.last_business_request = result['request']
        self.dual_active_lanes = 0
        self.dual_waiting_lanes = 0
        self.workflow = None
        self.workflow_preparing = False
        self.frame_requested = False
        self.state = 0
        self.business_action = None
        if resume_preview and self.capturing:
            self.stream_mode = 'preview'
            self.record_label.setText('预览中 · 不保存数据')
        summary = text
        if len(recognized) == 2:
            summary = '双路识别通过 · 人脸与掌静脉均已确认'
        elif recognized and not face_first:
            summary += ' · 另一路未确认'
        self.notices.show_notice('recognize', summary, 'success' if recognized else 'warning')
        self.flow_status.setText(summary + ' · 算法已停止')
        if recognized:
            self.speech.play('recognized', terminal=True)
        self._refresh_dual_cards()

    def _sync_algorithm_capabilities(self, reset=False):
        if not hasattr(self, 'registry_group') or not hasattr(self, 'business_params'):
            return
        capabilities = self.client.capabilities if self.client else 0
        same_client = self.client is self._capability_client
        changed = capabilities != self._algorithm_capabilities
        if not reset and same_client and not changed:
            return
        self._capability_client = self.client
        self._algorithm_capabilities = capabilities
        previous_algorithm = self.algorithm
        if self._face_first_unified():
            blocker = QtCore.QSignalBlocker(self.algorithm_buttons)
            self.algorithm_buttons.button(p.ALGO_BOTH).setChecked(True)
            del blocker
        elif reset or (same_client and changed) or not capabilities & p.CAP_PALM:
            blocker = QtCore.QSignalBlocker(self.algorithm_buttons)
            self.algorithm_buttons.button(p.ALGO_FACE).setChecked(True)
            del blocker
        self.mode_changed(query_registry=False,
                          reset_frames=reset or (same_client and changed) or
                          self.algorithm != previous_algorithm)
        self._set_algorithm_versions(self.client)

    def mode_changed(self, query_registry=True, reset_frames=True):
        if not hasattr(self, 'registry_group'):
            return
        # A selection made against current capabilities supersedes an older UI
        # snapshot; a later control refresh must not undo that explicit choice.
        self._capability_client = self.client
        self._algorithm_capabilities = self.client.capabilities if self.client else 0
        unified = self._face_first_unified()
        supported = bool(self._algorithm_capabilities & p.CAP_PALM)
        palm_button = self.algorithm_buttons.button(p.ALGO_PALM)
        palm_button.setVisible(not unified and supported)
        palm_button.setEnabled(not unified and supported)
        both_button = self.algorithm_buttons.button(p.ALGO_BOTH)
        both_supported = bool(self._algorithm_capabilities & p.CAP_BIO_BOTH and supported)
        both_button.setVisible(unified or both_supported)
        both_button.setEnabled(unified or both_supported)
        if unified:
            blocker = QtCore.QSignalBlocker(self.algorithm_buttons)
            both_button.setChecked(True)
            del blocker
        else:
            if self.algorithm == p.ALGO_BOTH and not both_supported:
                blocker = QtCore.QSignalBlocker(self.algorithm_buttons)
                self.algorithm_buttons.button(p.ALGO_FACE).setChecked(True)
                del blocker
                self._reset_dual_state()
            if not supported and self.algorithm == p.ALGO_PALM:
                blocker = QtCore.QSignalBlocker(self.algorithm_buttons)
                self.algorithm_buttons.button(p.ALGO_FACE).setChecked(True)
                del blocker
        self.mode.setVisible(not unified)
        dual = self.algorithm == p.ALGO_BOTH
        palm = self.algorithm == p.ALGO_PALM
        registry_palm = self._registry_algorithm() == p.ALGO_PALM
        name = '掌静脉' if palm else '人脸 + 掌静脉' if dual else '人脸'
        reg_name = '掌静脉' if registry_palm else '人脸'
        self.registry_group.setTitle((reg_name if unified else name) + '注册库管理')
        self.query.setText('刷新注册库')
        self.clear.setText('清空当前注册库')
        self.upload.setText('图片注册…' if palm else '图片注册…（活体必需）')
        self.upload.setVisible(not unified)
        self.register_button.setVisible(not unified)
        self.upload.setEnabled(not unified and not dual and self.client is not None and self.state in (0, 2))
        self.register_button.setEnabled(not unified and not dual and self.client is not None and self.state in (0, 2))
        if hasattr(self, 'registry_target_widget'):
            self.registry_target_widget.setVisible(unified)
            self.register_face_button.setVisible(unified)
            self.register_palm_button.setVisible(unified)
            self.register_face_button.setEnabled(unified and self.client is not None and self.state in (0, 2))
            self.register_palm_button.setEnabled(unified and self.client is not None and self.state in (0, 2))
            self._sync_unified_image_buttons(unified, self.client is not None and self.state in (0, 2))
        if reset_frames or self.preview.face_box is None:
            self.preview.object_label = '人脸' if unified else name
        if hasattr(self, 'dual_group'):
            dual_visible = unified or (dual and both_supported)
            self.dual_group.setTitle('人脸优先 + 掌静脉识别结果' if unified else '双路识别结果')
            self.dual_group.setVisible(dual_visible)
        if not dual:
            self._reset_dual_state()
        form = self.result_labels['face'].parentWidget().layout()
        form.labelForField(self.result_labels['face']).setText('检测目标')
        form.labelForField(self.result_labels['bbox']).setText('检测框 xywh')
        for field in ('scores', 'pose'):
            self.result_labels[field].setMinimumHeight(
                0 if (palm and not unified) else self.fontMetrics().lineSpacing() * 3 + 4)
        for field in ('live', 'pose'):
            form.labelForField(self.result_labels[field]).setVisible(unified or not palm)
            self.result_labels[field].setVisible(unified or not palm)
        form.setRowVisible(self.result_labels['paper_attack'], unified or not palm)
        form.setRowVisible(self.result_labels['palm_compare'], unified or palm)
        form.setRowVisible(self.result_labels['palm_hand'], unified or palm)
        form.setRowVisible(self.result_labels['palm_quality'], unified or palm)
        form.setRowVisible(self.result_labels['palm_keypoints'], unified or palm)
        self.params.setVisible(unified or not palm)
        self.palm_params.setVisible((unified and (self.client is None or supported)) or (palm and supported))
        self.ext2_params.setVisible((unified or not palm) and bool(
            self.client and self.client.capabilities & p.CAP_FACE_CONFIG_EXT2))
        self.face_config_actions.setVisible(unified or not palm)
        for algorithm, params in self.business_params.items():
            params.group.setVisible(algorithm == self.algorithm or dual or unified)
        self.recognize_button.setText('开始识别' if unified else '开始双路识别' if dual else '开始识别')
        for index in (1, 2, 4):
            self.business_group.layout().setRowVisible(self.policy_fields[index], unified or not palm)
        self.business_group.layout().setRowVisible(self.up_sign, unified or not palm)
        self.business_group.layout().setRowVisible(self.left_sign, unified or not palm)
        self.registry.clear()
        if reset_frames:
            self.clear_frames()
            self.notices.reset()
        if self.client and query_registry and (unified or not dual):
            self.command(face.REGISTRY)

    def _set_algorithm_versions(self, client=None):
        for name, label in self.algorithm_version_labels.items():
            supported = not client or name != 'palm' or bool(client.capabilities & p.CAP_PALM)
            value = getattr(client, name + '_algorithm_version', None) if client else None
            label.setText(((value or '固件未提供') if supported else '不支持') if client else '设备未连接')
            label.setToolTip(value or '')
            label.parentWidget().layout().setRowVisible(label, supported)

    def connect(self):
        if self.client or self.pending:
            return
        info = self.selected_port_info()
        if info and (info.vid, info.pid) == (0x1a86, 0x55d3):
            self.log_event('所选端口为烧录 / 日志串口，请选择 USB CDC')
            return
        self.connect_cancel = threading.Event()
        cancel = self.connect_cancel
        self.connecting = True
        self.connection.setText('正在连接…')
        self._set_algorithm_versions()
        self._set_rotation(None)
        self.rotation_status.setText('正在读取设备角度…')
        port = self.port.currentText()
        def work():
            client = Client(port, timeout=3, cancel_event=cancel)
            try:
                if not client.capabilities & p.CAP_DEVICE_WORKFLOW:
                    raise RuntimeError('固件不支持公共业务流程，请更新配套固件')
                rotation = None
                rotation_error = None
                if client.capabilities & p.CAP_ALGORITHM_ROTATION:
                    try:
                        rotation = p.decode_rotation(client.command(p.GET_ROTATION))
                    except Exception as exc:
                        if cancel.is_set():
                            raise
                        rotation_error = str(exc)
                config = client.command(
                    p.GET_CONFIG_EXT2 if client.capabilities & p.CAP_FACE_CONFIG_EXT2 else
                    p.GET_CONFIG_EXT if client.capabilities & p.CAP_FACE_RECOG_BLOCK else p.GET_CONFIG)
                palm = client.command(p.GET_PALM_CONFIG) if client.capabilities & p.CAP_PALM else None
                storage = struct.unpack('<I', client.command(p.BIO_STORAGE))[0]
                controls = p.parse_camera_controls(client.command(p.GET_CAMERA_CONTROLS)) \
                    if client.capabilities & p.CAP_CAMERA_CONTROLS else ()
                reg_caps = p.parse_camera_register_caps(client.command(p.GET_CAMERA_REG_CAPS)) \
                    if client.capabilities & p.CAP_CAMERA_REGISTERS else None
                measure_window = p.decode_measure_window_enabled(client.command(p.GET_MEASURE_WINDOW)) \
                    if client.capabilities & p.CAP_CAMERA_MEASURE_WINDOW else None
                fps = p.decode_camera_fps(client.command(p.GET_CAMERA_FPS)) \
                    if client.capabilities & p.CAP_CAMERA_MEASURE_WINDOW else None
                timing = p.parse_camera_timing_caps(client.command(p.GET_CAMERA_TIMING_CAPS)) \
                    if client.capabilities & p.CAP_CAMERA_TIMING else None
                area = client.command(p.GET_PALM_AREA) if (
                    client.capabilities & p.CAP_PALM and client.capabilities & p.CAP_PALM_DETAILS) else None
                tuning_enabled = p.decode_image_tuning_enabled(client.command(p.GET_IMAGE_TUNING)) \
                    if client.capabilities & p.CAP_IMAGE_TUNING_CONTROL else self.image_tuning_default_enabled
                if client.capabilities & p.CAP_TUNING_PROFILE:
                    try:
                        tuning_profile = p.decode_tuning_profile(client.command(p.GET_TUNING_PROFILE))
                    except Exception as exc:
                        tuning_profile = None
                        tuning_profile_error = str(exc)
                    else:
                        tuning_profile_error = None
                else:
                    tuning_profile = None
                    tuning_profile_error = None
                return (client, config, palm, storage, controls, reg_caps, measure_window, fps,
                        timing, area, rotation, rotation_error, tuning_enabled,
                        tuning_profile, tuning_profile_error)
            except Exception:
                client.close()
                raise
        def done(value):
            (client, config, palm, storage, controls, reg_caps, measure_window, fps, timing,
             area, rotation, rotation_error, tuning_enabled,
             tuning_profile, tuning_profile_error) = value
            if cancel.is_set():
                client.close()
                return
            self.client = client
            self._sync_algorithm_capabilities(reset=True)
            if getattr(client, 'face_details_error', None):
                self.log_event(f'人脸详情启用失败，使用旧版结果：{client.face_details_error}')
            self.manual_exposure = ManualExposureSession(client)
            client.metering_events_enabled = True
            client.set_activity_callback(lambda: self._io_ready.emit(client))
            self.width, self.height = client.width, client.height
            self.state = 0
            self.capturing = False
            self.minimum_session = 0
            self.last_business_request = 0
            self.clear_frames()
            self.notices.reset()
            self._set_face_config(config)
            self._set_rotation(rotation)
            if rotation_error is not None:
                self.rotation_status.setText('读取失败 · 角度未确认')
                self.log_event(f'设备角度读取失败：{rotation_error}；当前显示原图，重连可重试')
            elif rotation is None:
                self.rotation_status.setText('固件不支持角度读取')
            else:
                self.log_event(f'已从设备同步摄像头角度 {rotation}°')
            if palm is not None:
                self.palm_threshold.setValue(struct.unpack('<f', palm)[0])
            self.palm_area.setEnabled(area is not None)
            self.palm_area_apply.setEnabled(area is not None)
            self.palm_area_applied = struct.unpack('<f', area)[0] if area is not None else None
            if self.palm_area_applied is not None:
                self.palm_area.setValue(self.palm_area_applied*100)
            self.camera_control_runtime.clear()
            self._set_camera_control_values(controls)
            self._set_camera_reg_caps(reg_caps)
            self._set_camera_timing_caps(timing)
            self._set_measure_window_ui(measure_window)
            self._set_image_tuning_ui(tuning_enabled,
                                      bool(client.capabilities & p.CAP_IMAGE_TUNING_CONTROL))
            if tuning_profile is not None:
                for widget, value in zip(self.tuning_profile_values, tuning_profile):
                    widget.setValue(value)
                self.tuning_profile_status.setText('已读取设备保存的九档曝光值')
            elif tuning_profile_error:
                self.tuning_profile_status.setText(f'九档表读取失败：{tuning_profile_error}')
            else:
                self.tuning_profile_status.setText('当前固件不支持九档 profile')
            self.connection.setText(f'已连接 · {port} · {self.width}×{self.height}')
            self.log_event('连接成功，相机和算法均未启动')
            if storage:
                message = '注册数据格式不兼容，请先备份并手动初始化' if storage == 7 else '注册数据无法读取，请检查设备存储'
                self.log_event(message)
                self.notices.show_notice('abnormal', message, 'warning')
            def finish_connect():
                if client.capabilities & p.CAP_METERING_STATE:
                    # SUBSCRIBE is routed through Client, which adds the optional
                    # telemetry bit only for this GUI session.
                    self.command(p.SUBSCRIBE, struct.pack('<I', self.scene_subscription(client.capabilities, 0)),
                                 after=self._restore_workspace_sizes)
                else:
                    self._restore_workspace_sizes()
            if storage:
                finish_connect()
            else:
                self.command(face.REGISTRY, after=finish_connect)
            QtCore.QTimer.singleShot(0, self._restore_workspace_sizes)
        self.submit(work, done)

    def disconnect(self):
        # PySide exposes QObject.disconnect on derived Qt types unless this
        # override is declared on the concrete Python class.
        self._restore_manual_exposure_if_active()
        if isinstance(self.client, Client):
            self.client.set_activity_callback(None)
        Window.disconnect(self)
        self._face_first_camera_owner = False
        self._reset_dual_state()
        self._set_algorithm_versions()
        self.manual_exposure = None
        self._manual_exposure_state = None
        blocker = QtCore.QSignalBlocker(self.manual_exposure_mode)
        self.manual_exposure_mode.setChecked(False)
        del blocker
        self._set_rotation(None)
        self.algorithm_rotation.setEnabled(False)
        self.rotation_status.setText('设备未连接')
        self._set_camera_reg_caps(None)
        self._set_camera_timing_caps(None)
        self._set_image_tuning_ui(self.image_tuning_default_enabled, False)
        self.metering_state = None
        self.metering_revision = None
        self.metering_checked_values_revision = None
        self.metering_read_pending = False
        if hasattr(self, 'metering_overlay_check'):
            self.measure_window_change_pending = False
            self._set_measure_window_ui(None)
            self._sync_metering_ui()

    def _restore_manual_exposure_if_active(self):
        self.manual_exposure_timer.stop()
        self._manual_exposure_values.clear()
        session = self.manual_exposure
        if not session or not session.active or session.client is not self.client:
            return
        if self.pending:
            self.log_event('手动曝光未能在离开前恢复；请重启设备恢复传感器默认状态')
            return
        try:
            state = session.end()
        except Exception as exc:
            self.log_event(f'手动曝光恢复失败：{exc}；请重启设备恢复传感器默认状态')
            return
        blocker = QtCore.QSignalBlocker(self.manual_exposure_mode)
        self.manual_exposure_mode.setChecked(False)
        del blocker
        self._show_manual_exposure(state)
        self._set_image_tuning_ui(state.tuning_enabled)

    def _sync_unified_image_buttons(self, unified, ready):
        if not hasattr(self, 'register_face_image_button'):
            return
        chunked = bool(self.client and self.client.capabilities & p.CAP_IMAGE_UPLOAD_CHUNKED)
        palm_supported = bool(self.client and self.client.capabilities & p.CAP_PALM)
        missing_chunked = self.client is not None and not chunked
        self.register_face_image_button.setVisible(unified)
        self.register_palm_image_button.setVisible(unified)
        self.register_face_image_button.setEnabled(unified and ready and chunked)
        self.register_palm_image_button.setEnabled(unified and ready and chunked and palm_supported)
        self.register_face_image_button.setToolTip(
            '当前固件不支持分片图片注册，请更新固件' if missing_chunked else self._register_face_image_tooltip)
        self.register_palm_image_button.setToolTip(
            '当前固件不支持分片图片注册，请更新固件' if missing_chunked else self._register_palm_image_tooltip)

    def command(self, mid, payload=b'', after=None):
        if not self.client or self.pending:
            return
        client = self.client
        algorithm = self.algorithm
        registry_algorithm = self._registry_algorithm()
        if (algorithm == p.ALGO_BOTH and not self._face_first_unified() and
                mid in (face.START, face.STOP, face.REGISTER, face.REGISTRY,
                        face.DELETE, p.REGISTER_IMAGE)):
            self.log_event('人脸 + 掌静脉模式仅支持连续识别，注册库操作请切换到单算法')
            return
        if (algorithm == p.ALGO_BOTH and self._face_first_unified() and
                mid in (face.REGISTER, p.REGISTER_IMAGE, p.REGISTER_IMAGE_CHUNK)):
            self.log_event('请使用“注册人脸”或“注册掌静脉”执行单模态注册')
            return
        if (algorithm == p.ALGO_PALM and
                mid in (face.START, face.STOP, face.REGISTER, face.REGISTRY,
                        face.DELETE, p.REGISTER_IMAGE) and
                not self._selected_algorithm_supported()):
            return
        wire_mid, wire_payload = mid, payload
        if mid == face.GET_CONFIG:
            if client.capabilities & p.CAP_FACE_CONFIG_EXT2:
                wire_mid = p.GET_CONFIG_EXT2
            elif client.capabilities & p.CAP_FACE_RECOG_BLOCK:
                wire_mid = p.GET_CONFIG_EXT
        if mid == face.START and algorithm == p.ALGO_PALM:
            wire_mid = p.PALM_START
        if mid == face.REGISTRY:
            wire_mid, wire_payload = p.BIO_REGISTRY, struct.pack('<I', registry_algorithm)
            if registry_algorithm == p.ALGO_PALM and client.capabilities & p.CAP_PALM_DETAILS:
                wire_mid, wire_payload = p.PALM_REGISTRY_DETAILS, b''
        if mid == face.DELETE:
            wire_mid, wire_payload = p.BIO_DELETE, struct.pack('<I', registry_algorithm) + payload
        if p.requires_palm(wire_mid, wire_payload) and not client.capabilities & p.CAP_PALM:
            self.log_event('设备不支持掌静脉')
            return
        self.log_event(f'发送命令 · 0x{wire_mid:04x} · {len(wire_payload)} bytes')
        def work():
            data = client.command(wire_mid, wire_payload)
            status = struct.unpack('<5I', client.command(p.STATUS))
            camera = bool(struct.unpack('<I', client.command(p.CAMERA_STATUS))[0])
            return data, status, camera
        def done(value):
            if self.client is not client:
                return
            data, status, self.capturing = value
            self._update_camera_control_state()
            self.state = status[0]
            self.minimum_session = status[1]
            if len(status) >= 5:
                self.light.setValue(max(0, min(100, status[4])))
            if mid == face.REGISTRY:
                words = struct.unpack('<' + 'I' * (len(data) // 4), data)
                stride = 2 if wire_mid == p.PALM_REGISTRY_DETAILS else 1
                if not words or words[0] * stride != len(words) - 1:
                    raise ValueError('注册库响应错误')
                selected = self.selected_face_id()
                self.registry.clear()
                for index in range(words[0]):
                    identity = words[1 + index * stride]
                    side = ' · ' + p.PALM_HAND_NAMES.get(words[2 + index * stride], '未知') if stride == 2 else ''
                    item = Q.QListWidgetItem(f'ID {identity}{side}')
                    item.setData(QtCore.Qt.UserRole, identity)
                    self.registry.addItem(item)
                    if identity == selected:
                        self.registry.setCurrentItem(item)
            elif mid == face.GET_CONFIG:
                self._set_face_config(data)
            elif mid == p.SET_CONFIG_EXT2:
                self.recog_block_applied = struct.unpack_from('<I', wire_payload, 40)[0]
                self.ext2_applied = struct.unpack_from('<ffIffff', wire_payload, 44)
            elif mid == p.SET_CONFIG_EXT:
                self.recog_block_applied = struct.unpack_from('<I', wire_payload, 40)[0]
                self.ext2_applied = None
            elif mid == face.DEFAULT_CONFIG:
                self.business_action = lambda: self.command(face.GET_CONFIG)
            elif mid == p.GET_PALM_AREA:
                self.palm_area_applied = struct.unpack('<f', data)[0]
                self.palm_area.setValue(self.palm_area_applied*100)
            elif mid == p.GET_CAMERA_CONTROLS:
                self._set_camera_control_values(p.parse_camera_controls(data))
            elif mid in (p.CAMERA_START, p.CAMERA_STOP):
                self._clear_raw_overrides()
            if mid == p.GET_IMAGE_TUNING_CONFIG and len(data) == 16:
                values = p.decode_image_tuning_config(data)
                for w, value in zip(self.image_tuning_range_widgets, values): w.setValue(value // 100)
            if mid in (face.START, face.STOP):
                self.clear_frames()
            self.log_event(f'操作完成 · 0x{wire_mid:04x}')
            if after:
                after()
        self.submit(work, done)

    def _set_paper_controls_enabled(self, enabled):
        for control in (self.paper_out_threshold, self.paper_pro_threshold,
                        self.paper_nms_threshold, self.paper_pixel_size):
            control.setEnabled(bool(enabled))

    def _set_face_config(self, data):
        capabilities = self.client.capabilities if self.client else 0
        ext2 = bool(capabilities & p.CAP_FACE_CONFIG_EXT2)
        extended = bool(capabilities & p.CAP_FACE_RECOG_BLOCK)
        if ext2:
            values, block_size, tail = p.decode_face_config_ext2(data)
            (self.cascade_threshold.setValue(tail[0]), self.cascade_high.setValue(tail[1]))
            self.paper_enable.setChecked(bool(tail[2]))
            for box, setting in ((self.paper_out_threshold, tail[3]),
                                 (self.paper_pro_threshold, tail[4]),
                                 (self.paper_nms_threshold, tail[5]),
                                 (self.paper_pixel_size, tail[6])):
                box.setValue(setting)
            self.ext2_applied = tail
        else:
            values, block_size = p.decode_face_config(data, extended)
            self.ext2_applied = None
        for widget, setting in zip(self.fields, values):
            widget.setValue(setting)
        self.recog_block_size.setValue(block_size)
        self.recog_block_applied = block_size if extended or ext2 else None

    def apply(self):
        if not self.client:
            return super().apply()
        values = [box.value() for box in self.fields]
        try:
            if self.client.capabilities & p.CAP_FACE_CONFIG_EXT2:
                data = p.checked_face_config_ext2(
                    values, self.recog_block_size.value(),
                    self.cascade_threshold.value(), self.cascade_high.value(),
                    int(self.paper_enable.isChecked()),
                    self.paper_out_threshold.value(), self.paper_pro_threshold.value(),
                    self.paper_nms_threshold.value(), self.paper_pixel_size.value(),
                    self.height)
                mid = p.SET_CONFIG_EXT2
            elif self.client.capabilities & p.CAP_FACE_RECOG_BLOCK:
                data = p.checked_face_config(values, self.recog_block_size.value(), self.height)
                mid = p.SET_CONFIG_EXT
            else:
                return super().apply()
        except ValueError as exc:
            self.log_event(str(exc))
            return
        self.command(mid, data)

    def new_recorder(self, metadata):
        metadata = dict(metadata, camera_orientation=self.rotation_applied)
        return Recorder(self.output.text(), metadata, image_ids=(0x202, p.PREVIEW_IMAGE, p.PALM_IMAGE),
                        result_parsers={p.FACE_RESULT: p.parse_result, p.PALM_RESULT: p.parse_palm_result,
                                        p.FACE_SCENE: p.parse_face_scene, p.IMAGE_TUNING: p.parse_image_tuning})

    def start_stream(self, record):
        if not self.client or self.pending:
            return
        if record:
            try:
                self.recorder = self.new_recorder(dict(mode='capture', algorithm=self.algorithm,
                                                       width=self.width, height=self.height))
            except Exception as exc:
                self.log_event(str(exc))
                return
        self.headless_algorithm = False
        self.stream_mode = 'record' if record else 'preview'
        self.clear_frames()
        def started():
            self.recording_session = self.minimum_session
            self.record_label.setText(f'录制中：{self.recorder.path}' if self.recorder else '预览中 · 不保存数据')
        self.command(p.SUBSCRIBE, struct.pack('<I', self.scene_subscription(self.client.capabilities, 3)),
                     after=lambda: self.command(p.CAMERA_START, after=started))

    def lane_policy(self, algorithm, mode=None):
        values = [widget.value() for widget in self.policy_fields]
        params = self.business_params[algorithm]
        max_frames = values[0]
        if algorithm == p.ALGO_PALM and mode == 'register':
            # Palm registration shares one session-wide frame budget (unlike 4-stage
            # face registration); allow at least 240 frames so hand placement and
            # exposure micro-tuning do not time out well before timeout_ms.
            max_frames = max(max_frames, 240)
        return p.BusinessPolicy(max_frames=max_frames, fake_frames=values[1], window_frames=values[2],
            confirm_frames=values[3], pose_degrees=values[4], live_threshold=self.fields[2].value(),
            up_sign=self.up_sign.currentData(), left_sign=self.left_sign.currentData(),
            palm_samples=self.palm_samples.value(), timeout_ms=params.timeout_seconds.value() * 1000,
            match_threshold=params.match_threshold.value(), duplicate_threshold=params.duplicate_threshold.value(),
            palm_minimum_score=self.palm_threshold.value())

    def policy(self):
        return self.lane_policy(self.algorithm)

    def begin_workflow(self, mode, image=None, source=None, image_orientation=None,
                       target_algorithm=None):
        if not self.client or self.pending or self.workflow:
            return
        workflow_algorithm = self.algorithm if target_algorithm is None else target_algorithm
        if not self._selected_algorithm_supported(workflow_algorithm):
            return
        dual = workflow_algorithm == p.ALGO_BOTH
        if dual and (mode != 'recognize' or image is not None):
            self.log_event('人脸 + 掌静脉模式仅支持连续识别，注册请切换到单算法')
            return
        if image is not None:
            if (self._face_first_unified() and
                    not (self.client.capabilities & p.CAP_IMAGE_UPLOAD_CHUNKED)):
                self.log_event('当前固件不支持该模式下的图片注册，请更新固件')
                return
            if (not self.client.capabilities & p.CAP_ALGORITHM_ROTATION or
                    image_orientation not in (0, 90, 180, 270) or len(image) != self.width * self.height):
                self.log_event('图片注册需要已读取的设备角度和匹配的图像尺寸，请重新选择图片')
                return
        if image is None and not self._ensure_algorithm_ir(lambda: self.begin_workflow(
                mode, image=image, source=source, image_orientation=image_orientation,
                target_algorithm=target_algorithm), target_algorithm=target_algorithm):
            return
        started_at = time.monotonic()
        # Starting a business closes any capture recorder, which also clears
        # stream_mode. Keep the explicit preview intent so a later algorithm
        # start still uses the preview subscription while the camera remains on.
        resume_preview = self.stream_mode == 'preview' and self.capturing
        action = 3 if image is not None else 1 if mode == 'register' else 2
        try:
            policy = self.lane_policy(p.ALGO_FACE, mode=mode) if dual else self.lane_policy(workflow_algorithm, mode=mode)
            face_policy = self.lane_policy(p.ALGO_FACE) if dual else policy
            palm_policy = self.lane_policy(p.ALGO_PALM) if dual else None
            payload = (face_policy.encode_both(face_policy, palm_policy) if dual
                       else policy.encode(workflow_algorithm, action))
            if action == 1 and workflow_algorithm == p.ALGO_FACE and policy.pose_degrees >= self.fields[4].value():
                raise ValueError('注册角度必须小于算法头姿上限')
            self.finish_recording(True)
            self.recorder = self.new_recorder(dict(protocol='2.2', mode=mode, action=action,
                algorithm=workflow_algorithm,
                policy={'face': asdict(face_policy), 'palm': asdict(palm_policy)} if dual
                else asdict(policy),
                width=self.width, height=self.height,
                source=str(source) if source else 'camera', palm_minimum_area_ratio=self.palm_area_applied,
                image_camera_orientation=image_orientation, image_preprocessing='upright_to_camera' if image is not None else None,
                recog_block_size=self.recog_block_applied, camera_orientation=self.rotation_applied,
                algorithm_config=[w.value() for w in self.fields]))
        except Exception as exc:
            self.log_event(str(exc))
            return
        workflow_extra = (dict(dual=True, face_policy=face_policy,
                               palm_policy=palm_policy) if dual else {})
        self.workflow = SimpleNamespace(mode=mode, outcome=None, stage=0, policy=policy,
                                        started_at=started_at,
                                        resume_preview=resume_preview,
                                        algorithm=workflow_algorithm, **workflow_extra)
        self.workflow_preparing = True
        self.active_business_request = None
        self.recording_session = None
        self.last_business = None
        self.record_source = source
        self.notices.reset()
        self.clear_frames()
        if dual:
            self.dual_active_lanes = p.ALGO_FACE | p.ALGO_PALM
            self.dual_waiting_lanes = self.dual_active_lanes
            self._refresh_dual_cards()
        self.flow_status.setText((('正在准备掌静脉优先识别…' if self._palm_first_unified() else '正在准备人脸优先识别…')
                                  if (self.client.capabilities & p.CAP_BIO_FACE_FIRST_PALM)
                                  else '正在准备双路业务…') if dual else '正在准备业务…')
        client = self.client
        def work():
            if image is not None:
                current = p.decode_rotation(client.command(p.GET_ROTATION))
                if current != image_orientation:
                    raise ValueError('设备角度已变化，请重新选择图片并确认')
            client.command(p.SUBSCRIBE, struct.pack('<I', self.scene_subscription(client.capabilities, 3)))
            client.command(p.CMD_BIO_BEGIN_BOTH if dual else p.BIO_BEGIN, payload)
            if image is not None:
                if client.capabilities & p.CAP_IMAGE_UPLOAD_CHUNKED:
                    for chunk in p.encode_image_chunks(self.width, self.height, image):
                        client.command(p.REGISTER_IMAGE_CHUNK, chunk)
                else:
                    client.command(p.REGISTER_IMAGE, struct.pack('<HH', self.width, self.height) + image)
            return None
        def done(_):
            if self.client is client:
                self.workflow_preparing = False
                if self.recorder:
                    self.record_label.setText(f'业务录制：{self.recorder.path}')
        self.submit(work, done)

    def _ensure_algorithm_ir(self, continuation, target_algorithm=None):
        """Confirm the mode-specific illuminator level before starting an algorithm."""
        client = self.client
        if not client or not client.capabilities & p.CAP_LIGHT:
            return True
        algorithm = self.algorithm if target_algorithm is None else target_algorithm
        if algorithm == p.ALGO_BOTH:
            # Both lanes share one camera frame, so keep the current illumination
            # instead of switching to either lane's preferred level.
            self.log_event('双路识别沿用当前红外亮度')
            return True
        # Keep both Face and Palm at 100% DC IR; exposure tuning handles
        # close-up palm brightness without 100 Hz PWM rolling-shutter banding.
        target = 100
        if self.light.value() == target:
            return True
        algorithm_name = '掌静脉' if algorithm == p.ALGO_PALM else '人脸'
        answer = Q.QMessageBox.question(
            self, '切换红外亮度',
            f'启动{algorithm_name}算法前，是否将红外亮度切换到 {target}%？')
        if answer != Q.QMessageBox.Yes:
            return False
        self.command(face.IR, struct.pack('<I', target), after=continuation)
        return False

    def register_image(self, target_algorithm=None):
        if not self.client or self.pending or self.workflow:
            return
        workflow_algorithm = self.algorithm if target_algorithm is None else target_algorithm
        if workflow_algorithm == p.ALGO_BOTH:
            self.log_event(
                '请使用“图片注册人脸”或“图片注册掌静脉”执行单模态图片注册'
                if self._face_first_unified() else
                '人脸 + 掌静脉模式仅支持连续识别，图片注册请切换到单算法')
            return
        if not self._selected_algorithm_supported(workflow_algorithm):
            return
        if (self._face_first_unified() and
                not (self.client.capabilities & p.CAP_IMAGE_UPLOAD_CHUNKED)):
            self.log_event('当前固件不支持该模式下的图片注册，请更新固件')
            return
        if not self.client.capabilities & p.CAP_ALGORITHM_ROTATION:
            self.log_event('固件不支持读取摄像头角度，无法安全处理图片注册，请更新固件')
            return
        name, _ = Q.QFileDialog.getOpenFileName(self, '选择正立的注册图片', '', 'Images (*.png *.jpg *.jpeg *.bmp *.pgm)')
        if not name:
            return
        client = self.client
        width, height = self.width, self.height
        def work():
            from PIL import Image
            from .registration_image import prepare_image
            orientation = p.decode_rotation(client.command(p.GET_ROTATION))
            with Image.open(name) as source:
                data = prepare_image(source, width, height, orientation)
            return orientation, data
        def done(result):
            if self.client is not client:
                return
            orientation, data = result
            self._set_rotation(orientation)
            accepted = (self.confirm_registration_image(name, data, orientation)
                        if target_algorithm is None else
                        self.confirm_registration_image(
                            name, data, orientation, target_algorithm=workflow_algorithm))
            if accepted:
                # The current completion callback still owns pending; start on the next tick.
                self.business_action = lambda: self.begin_workflow(
                    'register', image=data, source=name, image_orientation=orientation,
                    target_algorithm=target_algorithm) if self.client is client else None
        self.submit(work, done)

    def confirm_registration_image(self, name, data, orientation, target_algorithm=None):
        workflow_algorithm = self.algorithm if target_algorithm is None else target_algorithm
        dialog = Q.QDialog(self)
        dialog.setObjectName('registrationImagePreview')
        dialog.setStyleSheet('QDialog#registrationImagePreview { background: #0b1015; color: #dce5ea; }')
        algorithm = '掌静脉' if workflow_algorithm == p.ALGO_PALM else '人脸'
        dialog.setWindowTitle(f'{algorithm}图片注册')
        layout = Q.QVBoxLayout(dialog)
        description = Q.QLabel(f'{Path(name).name}\n实际上传：{self.width} × {self.height} 灰度。\n设备摄像头角度 {orientation}°；正立原图裁剪缩放后顺时针旋转 {orientation}°，由引擎逆向旋回。')
        description.setWordWrap(True)
        layout.addWidget(description)
        preview = Q.QLabel()
        preview.setAlignment(QtCore.Qt.AlignCenter)
        image = QtGui.QImage(data, self.width, self.height, self.width, QtGui.QImage.Format_Grayscale8).copy()
        preview.setPixmap(QtGui.QPixmap.fromImage(image))
        layout.addWidget(preview)
        hint = Q.QLabel('确认后自动启动设备算法，检查有效性和重复模板，通过后写入注册库。\n'
                        '业务会自动录制；结束后停止算法并恢复原摄像头状态。' +
                        ('\n人脸图片仍需通过活体检查。' if workflow_algorithm == p.ALGO_FACE else ''))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        buttons = Q.QDialogButtonBox(Q.QDialogButtonBox.Cancel)
        buttons.button(Q.QDialogButtonBox.Cancel).setText('取消')
        confirm = buttons.addButton('注册此图片', Q.QDialogButtonBox.AcceptRole)
        confirm.setDefault(True)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        return dialog.exec() == Q.QDialog.Accepted

    def end_workflow(self, outcome='cancelled'):
        if self.workflow:
            if self.pending:
                self.business_action = lambda: self.end_workflow(outcome)
            else:
                self.command(p.BIO_CANCEL)

    def stop_stream(self):
        self._restore_manual_exposure_if_active()
        self._clear_metering_overlay()
        if self.workflow:
            if self.pending:
                self.business_action = self.stop_stream
            else:
                self.command(p.CAMERA_STOP)
        else:
            super().stop_stream()

    def request_frame(self):
        if self._dual_active():
            if self.client and self.client.capabilities & p.CAP_BIO_FACE_FIRST_PALM:
                # Face-first BIO_BEGIN_BOTH self-paces on device after each completed frame.
                return
            # Device workflow still needs one credit per fully processed frame.
            # request_frame is a no-op while frame_requested or a credit is in flight.
            super().request_frame()
            return
        if not self.workflow and not self.workflow_preparing:
            previous = self.frame_pending
            super().request_frame()
            if self.frame_pending is not None and self.frame_pending is not previous:
                self.frame_pending[1].add_done_callback(lambda future: self._io_ready.emit(None))

    @staticmethod



    def advance_workflow(self, result):
        # Raw result display must never independently confirm identity or commit.
        pass

    def enable_controls(self):
        self._sync_algorithm_capabilities()
        super().enable_controls()
        self._sync_metering_ui()
        if self.image_tuning_group is not None:
            self._set_image_tuning_ui(
                self.image_tuning_enabled,
                bool(self.client and self.client.capabilities & p.CAP_IMAGE_TUNING_CONTROL))
        if self.is_static_diagnostic():
            self.stream_info.setText('静态诊断 · 算法运行中')
        if 'scene' in self.result_labels:
            visible = bool(self.client and (
                (self.client.capabilities & p.CAP_IMAGE_TUNING and self.state != 4) or
                (self.client.capabilities & p.CAP_FACE_SCENE and
                 (self.algorithm == p.ALGO_FACE or self._face_first_unified()))))
            form = self.result_labels['scores'].parentWidget().layout()
            for field in ('scene',) + tuple(name for name, _ in BRIGHTNESS_FIELDS):
                form.setRowVisible(self.result_labels[field], visible)
            form.setRowVisible(self.result_labels['tuning_mode'], bool(visible and self.client.capabilities & p.CAP_IMAGE_TUNING))
        self._update_camera_control_state()
        if not hasattr(self, 'business_params'):
            return
        unified = self._face_first_unified()
        active = self.workflow is not None
        idle = self.client is not None and not self.pending
        self.mode.setEnabled(not self.pending and not active and self.state == 0 and self.recorder is None)
        self.upload.setEnabled(not unified and idle and not active and self.state in (0, 2))
        self.cancel_button.setEnabled(self.client is not None and active)
        for params in self.business_params.values():
            params.group.setEnabled(not active and not self.pending)
        self.palm_params.setEnabled(bool(self.client and self.client.capabilities & p.CAP_PALM)
                                    and idle and self.state == 0)
        if hasattr(self, 'recog_block_size'):
            self.recog_block_size.setEnabled(bool(self.client and (
                self.client.capabilities & (p.CAP_FACE_RECOG_BLOCK | p.CAP_FACE_CONFIG_EXT2)))
                                             and idle and self.state == 0 and not active)
        if hasattr(self, 'ext2_params'):
            ext2 = bool(self.client and self.client.capabilities & p.CAP_FACE_CONFIG_EXT2)
            self.ext2_params.setVisible(ext2 and (self.algorithm == p.ALGO_FACE or unified))
            self.ext2_params.setEnabled(ext2 and idle and self.state == 0 and not active)
        self.face_config_actions.setEnabled(self.params.isEnabled())
        self.initialize_button.setEnabled(idle and self.state == 0 and not active)
        self.start_button.setEnabled(self.start_button.isEnabled() and not active)
        self.preview_button.setEnabled(self.preview_button.isEnabled() and not active)
        self.algorithm_start.setEnabled(self.algorithm_start.isEnabled() and not active)
        self.algorithm_stop.setEnabled(self.client is not None and self.pending is None and
                                        (self.state != 0 or active))
        if self.algorithm == p.ALGO_PALM:
            for index in (1, 2, 4):
                self.policy_fields[index].setEnabled(False)
            self.up_sign.setEnabled(False)
            self.left_sign.setEnabled(False)
        if unified:
            self.register_button.setVisible(False)
            self.upload.setVisible(False)
            if hasattr(self, 'registry_target_widget'):
                self.registry_target_widget.setVisible(True)
                self.registry_target_widget.setEnabled(idle and not active)
                self.register_face_button.setVisible(True)
                self.register_face_button.setEnabled(idle and not active and self.state in (0, 2))
                self.register_palm_button.setVisible(True)
                self.register_palm_button.setEnabled(idle and not active and self.state in (0, 2))
                self._sync_unified_image_buttons(True, idle and not active and self.state in (0, 2))
        else:
            self.register_button.setVisible(True)
            self.upload.setVisible(True)
            if hasattr(self, 'registry_target_widget'):
                self.registry_target_widget.setVisible(False)
                self.register_face_button.setVisible(False)
                self.register_palm_button.setVisible(False)
                self._sync_unified_image_buttons(False, False)
            if self.algorithm == p.ALGO_BOTH:
                # Dual recognition never registers; image/realtime registration
                # stays in the single-algorithm tabs.
                self.register_button.setEnabled(False)
                self.upload.setEnabled(False)
                self.query.setEnabled(False)
                self.delete.setEnabled(False)
                self.clear.setEnabled(False)

    def update_business_progress(self):
        result = self.last_business
        if not self.workflow or not result or result['outcome_name'] != 'running':
            return
        policy = self.workflow.policy
        if result['algorithm'] == p.ALGO_FACE and result['action'] == 1:
            stage = min(result['stage'], 3)
            direction = ('请向上转头', '请向左转头', '请向下转头', '请向右转头')[stage]
            axis = 'Pitch' if stage % 2 == 0 else 'Yaw'
            sign = (policy.up_sign, policy.left_sign, -policy.up_sign, -policy.left_sign)[stage]
            pose = self.last_result
            same_frame = (pose and pose.get('algorithm') == p.ALGO_FACE and
                          (pose['session'], pose['frame']) == (result['session'], result['frame']))
            current = f"{pose[axis.lower()]:+.1f}°" if same_frame else '等待同帧结果'
            remaining = max(0, policy.max_frames - result['stage_frames'])
            self.flow_status.setText(
                f"{direction}（第 {stage + 1}/4 步，轻转并稍停） · 本步剩余 {remaining} 帧\n"
                f"当前 {axis} {current}，目标 {'≥' if sign > 0 else '≤'} {sign * policy.pose_degrees:+.0f}°\n"
                f"已处理 {result['frames']} 帧 · track {result['target']}")
        else:
            palm = result['algorithm'] == p.ALGO_PALM
            if palm and result['action'] == 1:
                current = self.last_result if self.last_result and self.last_result.get('algorithm') == p.ALGO_PALM else {}
                side = {0: '手别未知', 1: '左手', 2: '右手'}.get(current.get('hand_side', 0), '手别未知')
                quality = current.get('quality_score')
                quality_text = f' · 质量 {quality:.3f}' if quality is not None else ''
                reason = result.get('palm_reason', 0)
                guide = p.PALM_REASONS[reason] if reason < len(p.PALM_REASONS) else '处理中'
                side = {0: '手别未知', 1: '左手', 2: '右手'}.get(result.get('hand_side', 0), '手别未知')
                quality_text = f" · 当前 {result.get('quality_score', 0):.3f} · 最佳 {result.get('best_quality', 0):.3f}"
                self.flow_status.setText(
                    f"{guide} · {side} · 有效样本 {result['confirms']}/{policy.palm_samples}"
                    f"{quality_text} · 已处理 {result['frames']} 帧")
            else:
                reason = result.get('palm_reason', 0)
                guide = p.PALM_REASONS[reason] if palm and reason < len(p.PALM_REASONS) else '处理中'
                self.flow_status.setText(f"{guide} · 已处理 {result['frames']} 帧 · 确认 {result['confirms']}/{policy.confirm_frames}")

    def clear_frames(self):
        self.last_result = None
        self.face_details_result = None
        self._reset_dual_state()
        self.scene_frames.clear()
        self.tuning_frames.clear()
        self.scene_key = None
        self.palm_confirmation = None
        super().clear_frames()
        if 'scene' in self.result_labels:
            self.display_scene(None)
        if 'paper_attack' in self.result_labels:
            self.result_labels['paper_attack'].setText('--')

    def _display_paper_attack(self, result):
        attack = result.get('paper_attack', 0) if result else 0
        self.result_labels['paper_attack'].setText(
            f'检测到（{attack}）' if attack else '未检测到' if result else '--')
        if not attack and self.result_labels['recognized'].text() == '拒绝 · 纸张攻击':
            self.result_labels['recognized'].setText('待确认' if self.workflow else '未发起业务')
        if attack:
            self.result_labels['recognized'].setText('拒绝 · 纸张攻击')
            self.result_labels['identity'].setText('未匹配')
            self.notices.show_notice('abnormal', '纸张攻击', 'danger')
            if (self.preview.face_box and self.last_result and
                    self.last_result.get('algorithm') == p.ALGO_FACE):
                rect, _, score, *rest = self.preview.face_box
                self.preview.face_box = (rect, QtGui.QColor('#ffcc66'), score, *rest)
                self.preview.update()

    def is_static_diagnostic(self):
        return (self.state == 4 and not self.workflow and self.last_result is not None
                and self.last_result.get('static') and self.last_result.get('attempt') == 0)

    def scene_subscription(self, capabilities, mask):
        return p.face_scene_subscription(capabilities, mask) if self.scene_enabled else mask

    def display_scene(self, key):
        self.scene_key = key
        if (self.client and self.client.capabilities & p.CAP_IMAGE_TUNING and self.state != 4):
            candidates = [candidate for candidate in self.tuning_frames
                          if key is not None and candidate[0] == key[0] and candidate[1] <= key[1]]
            source = max(candidates) if candidates else None
            observation = self.tuning_frames.get(source)
            self.result_labels['scene'].setText(p.tuning_label(observation) if key else '—')
            self.result_labels['tuning_mode'].setText(p.tuning_mode_label(observation) if key else '—')
            # Face details must belong to this exact sampled observation.
            self._display_brightness(observation, self.scene_frames.get(source), source, key)
            return
        if 'tuning_mode' in self.result_labels:
            self.result_labels['tuning_mode'].setText('静态诊断 · 不写寄存器' if self.state == 4 else '—')
        source_key = key
        scene = self.scene_frames.get(key)
        if scene is None and key is not None:
            # Scheduled diagnostics are sparse. Keep provenance visible instead
            # of attaching a cached observation to the currently displayed frame.
            prior = [candidate for candidate in self.scene_frames
                     if candidate[0] == key[0] and candidate[1] < key[1]]
            if prior:
                source_key = max(prior)
                scene = self.scene_frames[source_key]
        self.result_labels['scene'].setText(p.scene_label(scene))
        valid = scene is not None and scene['flags'] & p.SCENE_VALID
        self._display_brightness(None, scene, source_key, key)

    def _display_brightness(self, observation, scene, source_key, key):
        for field, _ in BRIGHTNESS_FIELDS:
            self.result_labels[field].setText('—')
        if key is None or source_key is None:
            return
        if observation is not None:
            if not observation['valid']:
                return
            source = observation['source']
            field = {0: 'brightness_frame', 1: 'brightness_face',
                     2: 'brightness_palm', 3: 'brightness_roi'}.get(source)
            if field:
                self.result_labels[field].setText(f"{observation['mean_x100']/100:.2f}")
            highlights = observation.get('highlights_x10000')
            shadows = observation.get('shadows_x10000')
            # A no-target/palm observation must never reuse older face stats.
            scene = scene if source == 1 else None
            region = {0: '全图采样', 1: '人脸中心', 2: '手掌关键点矩形', 3: 'ROI'}.get(source, '未知区域')
        else:
            highlights = shadows = None
            region = '人脸中心'
        if scene is not None and scene['flags'] & p.SCENE_VALID:
            self.result_labels['brightness_face'].setText(f"{scene['face_mean_x100']/100:.2f}")
            self.result_labels['brightness_background'].setText(f"{scene['background_mean_x100']/100:.2f}")
            self.result_labels['brightness_sides'].setText(
                f"{scene['left_mean_x100']/100:.2f} / {scene['right_mean_x100']/100:.2f}")
            if highlights is None:
                highlights, shadows = scene['face_highlights_x10000'], scene['face_shadows_x10000']
        elif observation is None:
            return
        self.result_labels['brightness_sample'].setText(
            f"会话 {source_key[0]} · 帧 {source_key[1]} · 灰度 0～255")
        if highlights is not None and shadows is not None:
            self.result_labels['brightness_ratios'].setText(
                f"{highlights/100:.2f}% / {shadows/100:.2f}%（{region}）")

    def update_palm_confirmation(self):
        confirmed = self.palm_confirmation
        if (not confirmed or not self.last_key or self.last_key[:2] != confirmed[:2] or
                not self.last_result or self.last_result.get('algorithm') != p.ALGO_PALM or
                not self.preview.face_box):
            return
        rect, _, score, *rest = self.preview.face_box
        self.preview.face_box = (rect, QtGui.QColor('#80d6a7'), score, *rest)
        self.result_labels['recognized'].setText('已通过')
        self.result_labels['identity'].setText(str(confirmed[2]))
        self.preview.update()

    def _update_palm_frame_compare(self, result, frame_key, frame_matched=False):
        if self.workflow:
            return
        label = self.result_labels['palm_compare']
        if result.get('comparison_valid'):
            scores = f"Top1 {result['compare_score']:.3f}"
            if 'second_score' in result:
                scores += f" · Top2 {result['second_score']:.3f} · 间隔 {result['margin']:.3f}"
            if result['compare_score'] < self.business_params[p.ALGO_PALM].match_threshold.value():
                reason = ' · 相似度不足'
            elif 'margin' not in result:
                reason = ' · 缺少间隔信息，仅供调试'
            elif result['margin'] <= .10:
                reason = ' · 间隔不足'
            else:
                reason = ' · 候选分数达标，待业务确认'
            label.setText(
                f"{scores}{reason} · {'确认' if frame_matched else '候选'} ID {result['candidate_id']}\n"
                f"会话 / 帧 {frame_key[0]} / {frame_key[1]}")
        else:
            reason = ('固件未上报逐帧比对分数，请更新固件' if 'comparison_valid' not in result else
                      '未检测到手掌' if not result['has_palm'] else
                      '无有效特征' if not result['feature_count'] else
                      '无可比对模板' if not result['compare_count'] else '比对结果无效')
            label.setText(reason)

    def update_palm_comparison(self, result):
        if result['algorithm'] != p.ALGO_PALM or result['action'] != 2:
            return
        label = self.result_labels['palm_compare']
        if 'compare_score' not in result or not result['frame']:
            label.setText('--')
            return
        match = f"确认 ID {result['candidate_id']}" if result['matched'] else '未匹配'
        scores = f"Top1 {result['compare_score']:.3f}"
        if 'second_score' in result:
            scores += f" · Top2 {result['second_score']:.3f} · 间隔 {result['margin']:.3f}"
        label.setText(f"{scores} · {match}\n会话 / 帧 {result['session']} / {result['frame']}")

    def handle_event(self, event):
        if (event.message_id in (p.PALM_RESULT, p.PALM_IMAGE) and
                not (self.client and self.client.capabilities & (p.CAP_PALM | p.CAP_BIO_BOTH))):
            return
        if event.message_id == p.METERING_STATE:
            try:
                self._accept_metering_state(p.parse_metering_state(event.payload))
            except ValueError as exc:
                self.log_event(f'测光状态反馈无效：{exc}')
            return
        if event.message_id == p.BIO_WORKFLOW:
            result = p.parse_business(event.payload)
            if not self.workflow or result['request'] <= self.last_business_request:
                return
            dual = bool(getattr(self.workflow, 'dual', False))
            if dual:
                if result['algorithm'] not in (p.ALGO_FACE, p.ALGO_PALM):
                    return
                previous = self.dual_lane_business.get((result['request'], result['algorithm']))
                if previous and (previous['session'], previous['frame']) == (
                        result['session'], result['frame']) and \
                        previous['outcome_name'] == result['outcome_name']:
                    return
                if previous and previous['outcome_name'] not in ('idle', 'commit', 'running') and \
                        (result['session'], result['frame']) < (previous['session'], previous['frame']):
                    return
            elif self.active_business_request is not None and result['request'] != self.active_business_request:
                return
            if (result['algorithm'] == p.ALGO_PALM and
                    not self.client.capabilities & (p.CAP_PALM | p.CAP_BIO_BOTH)):
                return
            details = self.face_details_result
            paper_attack = bool(result['algorithm'] == p.ALGO_FACE and (
                result['events'] & p.BIO_PAPER_ATTACK or
                (details and details.get('paper_attack') == 1 and
                 (details['session'], details['frame']) == (result['session'], result['frame']))))
            if paper_attack and result['outcome_name'] in ('commit', 'recognized', 'saved'):
                result.update(outcome=7, outcome_name='failed')
            if dual:
                self._handle_dual_business(result, paper_attack)
                return
            self.active_business_request = result['request']
            self.recording_session = self.minimum_session = result['session']
            self.last_business = result
            self.workflow.stage = result['stage']
            if self.recorder:
                # result already carries the lane algorithm; keep it explicit in JSONL.
                self.recorder.add(dict(event='business', **{**result, 'algorithm': result['algorithm']}))
            outcome = result['outcome_name']
            self.update_palm_comparison(result)
            if outcome == 'running':
                if 'matched' in result and result['algorithm'] == p.ALGO_FACE:
                    self.result_labels['identity'].setText(str(result['candidate_id']) if result['matched'] else '未匹配')
                    self.result_labels['scores'].setText(f"比对 {result['compare_score']:.3f}")
                directions = ('请向上转头', '请向左转头', '请向下转头', '请向右转头')
                guide = (directions[min(result['stage'], 3)] if result['algorithm'] == 1 else '请保持掌心稳定') if result['action'] == 1 else '处理中'
                self.update_business_progress()
                self.notices.show_notice('register' if result['action'] != 2 else 'recognize', guide)
                if result['algorithm'] == 1 and result['action'] == 1:
                    self.speech.play(('up', 'left', 'down', 'right')[min(result['stage'], 3)])
                if result['events'] & 4:
                    self.notices.show_notice('fake', '非活体', 'danger')
                    self.speech.play('fake', terminal=True)
                if paper_attack:
                    self.result_labels['recognized'].setText('拒绝 · 纸张攻击')
                    self.result_labels['identity'].setText('未匹配')
                    self.notices.show_notice('abnormal', '纸张攻击', 'danger')
                    self.speech.play('fake', terminal=True)
            elif outcome not in ('idle', 'commit'):
                if (outcome == 'recognized' and result['algorithm'] == p.ALGO_PALM and
                        result['action'] == 2 and not result['error']):
                    self.palm_confirmation = (result['session'], result['frame'], result['identity'])
                    self.update_palm_confirmation()
                self.workflow.outcome = outcome
                self.last_business_request = result['request']
                status = result['template_status']
                text = {'recognized': f"识别通过\nID {result['identity']}", 'saved': f"注册成功\nID {result['identity']}",
                        'timeout': '执行超时', 'cancelled': '已取消'}.get(outcome,
                        {1: '无有效目标或特征', 2: '存储或设备错误', 3: '注册库已满', 4: '重复注册',
                         5: '活体未通过', 6: '模板尚未同步'}.get(status, '业务失败'))
                if paper_attack:
                    text = '纸张攻击'
                    self.speech.play('fake', terminal=True)
                if outcome == 'failed' and result.get('palm_reason'):
                    reason = result['palm_reason']
                    text = p.PALM_REASONS[reason] if reason < len(p.PALM_REASONS) else text
                tone = 'success' if outcome == 'recognized' else 'registered' if outcome == 'saved' else 'warning'
                self.notices.show_notice('recognize' if result['action'] == 2 else 'register', text, tone)
                self.flow_status.setText(text.replace('\n', ' · ') +
                    (' · 设备异常，请检查日志' if result['error'] else ' · 算法已停止'))
                cue = {'recognized': 'recognized', 'saved': 'registered', 'timeout': 'timeout'}.get(outcome)
                if status in (3, 4, 5):
                    cue = {3: 'full', 4: 'duplicate', 5: 'fake'}[status]
                if cue:
                    self.speech.play(cue, terminal=True)
                if self.recorder:
                    self.recorder.metadata.update(outcome=outcome, terminal=result)
                resume_preview = bool(getattr(self.workflow, 'resume_preview', False))
                self.finish_recording(not result['error'] and status not in (2, 6))
                if resume_preview and self.capturing:
                    self.stream_mode = 'preview'
                    self.record_label.setText('预览中 · 不保存数据')
                self.workflow = None
                self.workflow_preparing = False
                self.frame_requested = False
                self.state = 0
                self.update_palm_comparison(result)
                self.business_action = lambda: self.command(face.REGISTRY)
            return
        if self.workflow_preparing and self.active_business_request is None:
            return
        if self.recorder:
            is_frame = event.message_id in (p.FACE_RESULT, p.FACE_SCENE, p.IMAGE_TUNING, p.PALM_RESULT, 0x202, p.PALM_IMAGE, p.PREVIEW_IMAGE)
            if not is_frame or self.recording_session is None or struct.unpack_from('<I', event.payload)[0] >= self.recording_session:
                self.recorder.add(event)
        if event.message_id == p.FRAME_STATUS:
            self.state, _, _, _, error = struct.unpack('<5I', event.payload)
            if error:
                self.log_event(f'设备状态错误：{error}')
        elif event.message_id == p.CAMERA_STATE:
            self.capturing = bool(struct.unpack('<I', event.payload)[0])
            self._sync_metering_ui()
        elif event.message_id == p.IMAGE_TUNING:
            observation = p.parse_image_tuning(event.payload)
            key = (observation['session'], observation['frame'])
            allowed = (0, 1, 2, 3) if self._face_first_unified() else (0, 1 if self.algorithm == p.ALGO_FACE else 2, 3)
            if (observation['source'] not in allowed or key[0] < self.minimum_session or
                    (self.scene_key and key < self.scene_key)):
                return
            observed_at = time.monotonic()
            self.tuning_frames[key] = observation
            while len(self.tuning_frames) > 8:
                del self.tuning_frames[min(self.tuning_frames)]
            if key == self.scene_key:
                self.display_scene(key)
        elif event.message_id == p.FACE_SCENE:
            scene = p.parse_face_scene(event.payload)
            key = (scene['session'], scene['frame'])
            if ((self.algorithm != p.ALGO_FACE and not self._face_first_unified()) or
                    key[0] < self.minimum_session or
                    (self.scene_key and key < self.scene_key)):
                return
            self.scene_frames[key] = scene
            # Bound diagnostics even if a result/image is lost.
            while len(self.scene_frames) > 8:
                del self.scene_frames[min(self.scene_frames)]
            if key == self.scene_key:
                self.display_scene(key)
        elif event.message_id in (p.FACE_RESULT, p.PALM_RESULT):
            result = p.parse_result(event.payload) if event.message_id == p.FACE_RESULT else p.parse_palm_result(event.payload)
            result['algorithm'] = 1 if event.message_id == p.FACE_RESULT else 2
            if event.message_id == p.FACE_RESULT and result['session'] >= self.minimum_session:
                previous = self.face_details_result
                if previous is None or (result['session'], result['frame']) >= (previous['session'], previous['frame']):
                    self.face_details_result = result
                    self._display_paper_attack(result)
                    if result['paper_attack'] and not (previous and previous['paper_attack']):
                        self.log_event(f"纸张攻击 · 会话 {result['session']} / 帧 {result['frame']} · paper_attack={result['paper_attack']}")
            if self._dual_active() or self._face_first_continuous():
                lane = result['algorithm']
                self.dual_lane_results[lane] = result
                self.dual_frame_results[(result['session'], result['frame'], lane)] = result
                expected_lanes = self._expected_dual_lanes(result['session'], result['frame'])
                self._dual_frame_progress(result['session'], result['frame'], expected_lanes)
                self._refresh_dual_cards()
                return
            if self.algorithm == p.ALGO_BOTH and not (self.workflow and not getattr(self.workflow, 'dual', False)):
                # Trailing lane results after the dual session ended.
                return
            if self.headless_algorithm:
                self._record_headless_result()
                self.display_scene((result['session'], result['frame']))
            key = (result['session'], result['frame'], result.get('static', int(bool(self.workflow and self.record_source))))
            self.results[key] = result
            if self.headless_algorithm:
                return
            # Palm static flag is in the paired image, not the legacy result.
            for image_key in list(self.images):
                if image_key[:2] == key[:2]:
                    if image_key != key:
                        self.results[image_key] = self.results.pop(key)
                    self.render(image_key)
                    break
            else:
                self.render(key)
        elif event.message_id in (0x202, p.PALM_IMAGE, p.PREVIEW_IMAGE):
            if self.headless_algorithm:
                return  # Ignore in-flight images from the previous subscription.
            info, gray = p.parse_image(event.payload)
            key = info[:3]
            if info[3:] != (self.width, self.height):
                raise ValueError('图像尺寸与握手不符')
            self.rate_frames += 1
            if event.message_id == p.PREVIEW_IMAGE:
                self.show_frame(key, gray, None)
            else:
                self.images[key] = gray
                if self._dual_active() or self._face_first_continuous():
                    session, frame = key[:2]
                    expected_lanes = self._expected_dual_lanes(session, frame)
                    if all((session, frame, lane) in self.dual_frame_results
                           for lane in (p.ALGO_FACE, p.ALGO_PALM)
                           if expected_lanes & lane):
                        self._render_dual_frame(key)
                        self._dual_frame_progress(session, frame, expected_lanes)
                    return
                if self.algorithm == p.ALGO_BOTH and not (self.workflow and not getattr(self.workflow, 'dual', False)):
                    return
                for result_key in list(self.results):
                    if result_key[:2] == key[:2] and result_key != key:
                        self.results[key] = self.results.pop(result_key)
                self.render(key)

    def show_frame(self, key, gray, result):
        return self._show_frame_impl(key, gray, result)

    def _show_frame_impl(self, key, gray, result):
        if key[0] < self.minimum_session or (self.last_key and key[:2] <= self.last_key[:2]):
            return
        self.display_scene(key[:2] if result else None)
        self.last_result = result
        if result is None or result.get('algorithm') == 1:
            if self._dual_overlay_boxes:
                self._dual_overlay_boxes = ()
                self._sync_metering_ui()
            self.preview.object_label = '人脸'
            super().show_frame(key, gray, result)
            self._display_paper_attack(result)
            if result and result.get('paper_attack'):
                filters = self.result_labels['filters']
                filters.setText('纸张攻击' + (' / ' + filters.text() if filters.text() != '--' else ''))
            if self.is_static_diagnostic():
                self.frame_requested = False
                self.stream_info.setText('静态诊断 · 算法运行中')
            self.update_business_progress()
            return
        if key[0] < self.minimum_session or (self.last_key and key[:2] <= self.last_key[:2]):
            return
        if self._dual_overlay_boxes:
            self._dual_overlay_boxes = ()
            self._sync_metering_ui()
        self.last_key, self.gray = key, gray
        self.frame_requested = False
        self.preview.image = QtGui.QImage(gray, self.width, self.height, self.width, QtGui.QImage.Format_Grayscale8).copy()
        frame_matched = False  # Only the authoritative business event may confirm identity.
        self.preview.object_label = '掌静脉'
        self.preview.face_box = (QtCore.QRectF(result['x'], result['y'], result['w'], result['h']),
                                 QtGui.QColor('#80d6a7' if frame_matched else '#ffcc66'),
                                 result['score'], '掌静脉') if result['has_palm'] else None
        self.preview.update()
        labels = self.result_labels
        labels['mode'].setText('静态输入 · 同帧结果' if key[2] else '实时输入 · 同帧结果')
        labels['frame'].setText(f'{key[0]} / {key[1]}')
        labels['face'].setText('检测到手掌' if result['has_palm'] else '未检测到手掌')
        labels['bbox'].setText(f"{result['x']}, {result['y']}, {result['w']}, {result['h']}")
        labels['scores'].setText(f"检测 {result['score']:.3f}")
        side_names = {0: '未知，请调整手掌角度', 1: '左手', 2: '右手'}
        labels['palm_hand'].setText(side_names.get(result.get('hand_side', 0), '未知') +
            f" · 关键点可靠度 {result.get('hand_side_score', 0):.3f}")
        quality = result.get('quality_score')
        labels['palm_quality'].setText((f'{quality:.3f}' if quality is not None else '--') +
            (f" · 面积 {result['area_ratio']:.1%} / 要求 {result['minimum_area_ratio']:.1%}" if 'area_ratio' in result else ''))
        keypoints = result.get('keypoints')
        if keypoints:
            labels['palm_keypoints'].setText(' · '.join(
                f"{index + 1}: ({point['x']}, {point['y']}) · {point['score']:.2f} · 可见 {point['visible']:.2f}"
                for index, point in enumerate(keypoints)))
        else:
            labels['palm_keypoints'].setText(
                '固件未上报关键点' if result.get('has_palm') else '--')
        self._update_palm_frame_compare(result, key[:2], frame_matched)
        labels['track'].setText(f"特征 {result['feature_count']} 维")
        labels['identity'].setText('由业务事件确认')
        labels['recognized'].setText('待确认' if self.workflow else '未发起业务')
        for name in ('live', 'pose', 'filters'):
            labels[name].setText('不支持' if name != 'filters' else '--')
        if 'fully_visible' in result and result['has_palm']:
            labels['filters'].setText('完整性通过' if result['fully_visible'] else
                '关键点面积不足' if result['area_ratio'] < result['minimum_area_ratio'] else '关键点贴边或越界')
        self.update_palm_confirmation()
        self.update_business_progress()

    def closeEvent(self, event):
        self._closing = True
        self.timer.stop()
        self.speech.player.stop()
        if self.connect_cancel:
            self.connect_cancel.set()
        self._restore_manual_exposure_if_active()
        if self.client:
            self.client.close()
        self.pool.shutdown(wait=True, cancel_futures=True)
        if self.pending:
            future, _ = self.pending
            if not future.cancelled() and future.exception() is None:
                value = future.result()
                if isinstance(value, tuple) and value and isinstance(value[0], Client):
                    value[0].close()
        self.finish_recording(False)
        event.accept()


def main():
    app = Q.QApplication(sys.argv)
    app.setStyle('Fusion')
    if not QtGui.QFontDatabase.families() and sys.platform == 'win32':
        font = Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'Fonts/msyh.ttc'
        if font.is_file():
            QtGui.QFontDatabase.addApplicationFont(str(font))
    window = Workbench()
    window.show()
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
