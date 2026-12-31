"""Dark CUP2 workbench with independent camera, recording and algorithm controls."""
import collections
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import struct
import sys
import threading
import time
from PySide6 import QtCore, QtGui, QtWidgets as Q
from tools.face_detect import protocol as p
from tools.face_detect.client import Client
from .recorder import Recorder
from .workflow import Workflow, Policy
from .speech import Speech
from .notices import BusinessNotices
from .style import STYLE_TEMPLATE

STATE_NAMES = ('已停止', '启动中', '运行中', '实时注册中', '静态注册中', '停止中', '错误')
COMMAND_NAMES = {
    p.START: '启动算法', p.STOP: '停止算法', p.CAMERA_START: '开始摄像头采集',
    p.CAMERA_STOP: '停止采集 / 预览', p.REGISTER: '实时注册', p.CANCEL: '取消注册',
    p.GET_CONFIG: '读取参数', p.SET_CONFIG: '保存参数', p.DEFAULT_CONFIG: '恢复默认参数',
    p.REGISTRY: '刷新人脸库', p.DELETE: '删除人脸', p.IR: '设置补光', p.REGISTER_IMAGE: '静态图片注册',
}


class NoWheelSpinBox(Q.QSpinBox):
    """Prevent accidental parameter changes while scrolling the left panel."""

    def wheelEvent(self, event):
        event.ignore()


class NoWheelDoubleSpinBox(Q.QDoubleSpinBox):
    """Double precision variant of :class:`NoWheelSpinBox`."""

    def wheelEvent(self, event):
        event.ignore()


class LiveView(Q.QWidget):
    def __init__(self):
        super().__init__()
        self.image = None
        self.face_box = None
        self.metering_boxes = ()
        self.smooth = True
        self.rotation = 0
        self.object_label = '人脸'
        self.empty_text = '等待摄像头画面\n点击“开始预览”或“开始采集”'
        self.setMinimumSize(320, 240)
        self.setSizePolicy(Q.QSizePolicy.Ignored, Q.QSizePolicy.Expanding)

    def set_rotation(self, degrees):
        if degrees not in (0, 90, 180, 270):
            raise ValueError('Preview rotation must be 0, 90, 180 or 270')
        self.rotation = degrees
        self.update()

    def _image_layout(self):
        """Return the letterbox and raw-image-to-widget transform; pixels stay raw."""
        source_size = self.image.size()
        if self.rotation in (90, 270):
            source_size.transpose()
        size = source_size.scaled(self.size(), QtCore.Qt.KeepAspectRatio)
        target = QtCore.QRect(QtCore.QPoint(), size)
        target.moveCenter(self.rect().center())
        sx, sy = target.width() / source_size.width(), target.height() / source_size.height()
        x, y = target.x(), target.y()
        w, h = self.image.width(), self.image.height()
        transforms = {
            0: (sx, 0, 0, sy, x, y),
            90: (0, sy, -sx, 0, x + h * sx, y),
            180: (-sx, 0, 0, -sy, x + w * sx, y + h * sy),
            270: (0, -sy, sx, 0, x, y + w * sy),
        }
        return target, QtGui.QTransform(*transforms[self.rotation])

    def _draw_box_badge(self, painter, target, box, color, text):
        metrics = painter.fontMetrics()
        padding, gap = 4, 4
        width = min(metrics.horizontalAdvance(text) + 2 * padding, target.width())
        height = metrics.height() + 2 * padding
        bounds = QtCore.QRectF(target)
        x = max(bounds.left(), min(box.left(), bounds.right() - width))
        y = box.top() - gap - height
        if y < bounds.top():
            y = box.bottom() + gap
        # If neither side fits, keep the label inside the camera image.
        y = max(bounds.top(), min(y, bounds.bottom() - height))
        label = QtCore.QRectF(x, y, width, height)
        painter.fillRect(label, QtGui.QColor('#080d11'))
        painter.setPen(color)
        painter.drawText(label.adjusted(padding, 0, -padding, 0),
                         QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, text)

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), QtGui.QColor('#080d11'))
        if self.image is None:
            painter.setPen(QtGui.QColor('#9fc3cf'))
            painter.drawText(self.rect(), QtCore.Qt.AlignCenter, self.empty_text)
        else:
            painter.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, self.smooth)
            target, transform = self._image_layout()
            if self.rotation == 0:
                painter.drawImage(target, self.image)
            else:
                painter.save()
                painter.setWorldTransform(transform, True)
                painter.drawImage(QtCore.QPointF(0, 0), self.image)
                painter.restore()
            for item in self.metering_boxes:
                rect, color, style, label = item[:4]
                badge = bool(item[4]) if len(item) > 4 else False
                painter.save()
                painter.setClipRect(target)
                painter.setRenderHint(QtGui.QPainter.Antialiasing, False)
                painter.setPen(QtGui.QPen(color, 2, style))
                box = transform.mapRect(rect)
                painter.drawRect(box)
                if badge:
                    self._draw_box_badge(painter, target, box, color, label)
                else:
                    painter.drawText(box.adjusted(3, 3, -3, -3),
                                     QtCore.Qt.AlignBottom | QtCore.Qt.AlignLeft, label)
                painter.restore()
            if self.face_box is not None:
                rect, color, score = self.face_box[:3]
                prefix = self.face_box[3] if len(self.face_box) > 3 and self.face_box[3] else self.object_label
                # Map algorithm coordinates into the letterboxed viewport, then
                # draw the overlay without passing it through image interpolation.
                box = transform.mapRect(rect)
                painter.save()
                painter.setClipRect(target)
                painter.setRenderHint(QtGui.QPainter.Antialiasing, False)
                painter.setPen(QtGui.QPen(color, 2))
                painter.drawRect(box)
                self._draw_box_badge(painter, target, box, color, f'{prefix} {score:.3f}')
                painter.restore()
        painter.end()


class Window(Q.QMainWindow):
    settings_application = 'FaceDetectWorkbench'
    default_face_config = p.DEFAULTS
    default_max_frames = 30
    def __init__(self):
        super().__init__()
        self.setWindowTitle('Face Detect — CUP2 2.2')
        self.setStyleSheet(STYLE_TEMPLATE)
        font = QtGui.QFont()
        font.setFamilies(['Microsoft YaHei UI', 'Noto Sans CJK SC', 'Noto Sans SC', 'DejaVu Sans'])
        self.setFont(font)
        self.client = None
        self.pending = None
        self.frame_pending = None
        self.connecting = False
        self.connect_cancel = None
        self.recorder = None
        self.state = 0
        self.width, self.height = 320, 240
        self.workflow = None
        self.workflow_preparing = False
        self.business_action = None
        self.frame_requested = False
        self.frame_requested_at = 0
        self.capturing = False
        self.stream_mode = None
        self.preview_mode = False
        self.gray = None
        self.last_key = None
        self.minimum_session = 0
        self.recording_session = None
        self.images = collections.OrderedDict()
        self.results = collections.OrderedDict()
        self.image_registration_pending = False
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.settings = QtCore.QSettings('ListenAI', self.settings_application)
        self.rate_start = time.monotonic()
        self.rate_frames = 0
        self._build_ui()
        self.speech = Speech(self, self.log_event)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(30)
        self.resize(1440, 920)
        self.enable_controls()

    @staticmethod
    def button(text, fn, layout):
        button = Q.QPushButton(text)
        button.clicked.connect(fn)
        layout.addWidget(button)
        return button

    @staticmethod
    def scroll(widget):
        area = Q.QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(Q.QFrame.NoFrame)
        area.setWidget(widget)
        area.setMinimumWidth(280)
        return area

    def _build_ui(self):
        root = Q.QWidget()
        self.setCentralWidget(root)
        layout = Q.QVBoxLayout(root)
        self.header = Q.QWidget()
        header = Q.QHBoxLayout(self.header)
        header.setContentsMargins(0, 0, 0, 0)
        title = Q.QLabel('CUP2  /  FACE DETECT')
        title.setObjectName('title')
        header.addWidget(title)
        header.addStretch()
        self.button('预览模式', lambda: self.set_preview_mode(True), header)
        self.connection = Q.QLabel('未连接')
        self.connection.setObjectName('connection')
        header.addWidget(self.connection)
        layout.addWidget(self.header)
        self.vertical = Q.QSplitter(QtCore.Qt.Vertical)
        self.workspace = Q.QSplitter(QtCore.Qt.Horizontal)
        self.control_panel = self.scroll(self._controls())
        self.workspace.addWidget(self.control_panel)
        center = Q.QWidget()
        center_layout = Q.QVBoxLayout(center)
        center_layout.setContentsMargins(4, 0, 4, 0)
        self.stream_info = Q.QLabel('摄像头未采集 · 算法已停止')
        self.stream_info.setObjectName('streamInfo')
        center_layout.addWidget(self.stream_info)
        center_layout.addWidget(self.flow_status)
        self.preview = LiveView()
        center_layout.addWidget(self.preview, 1)
        self.notices = BusinessNotices()
        center_layout.addWidget(self.notices)
        overlay = Q.QVBoxLayout(self.preview)
        self.return_button = Q.QPushButton('返回工作台  Esc')
        self.return_button.clicked.connect(lambda: self.set_preview_mode(False))
        overlay.addWidget(self.return_button, 0, QtCore.Qt.AlignRight | QtCore.Qt.AlignTop)
        overlay.addStretch()
        self.return_button.hide()
        self.footer = Q.QWidget()
        footer = Q.QHBoxLayout(self.footer)
        footer.setContentsMargins(0, 0, 0, 0)
        smooth = Q.QCheckBox('平滑缩放')
        smooth.setChecked(True)
        smooth.toggled.connect(self.set_smooth)
        footer.addWidget(smooth)
        self.button('保存当前画面', self.save_image, footer)
        self.rate_info = Q.QLabel('接收 -- 帧/秒')
        self.rate_info.setObjectName('rateInfo')
        footer.addWidget(self.rate_info)
        center_layout.addWidget(self.footer)
        self.workspace.addWidget(center)
        self.result_panel = self.scroll(self._results_panel())
        self.result_panel.setObjectName('resultPanel')
        self.workspace.addWidget(self.result_panel)
        self.workspace.setStretchFactor(1, 1)
        self.workspace.setSizes([310, 750, 340])
        self.vertical.addWidget(self.workspace)
        self.log_group = Q.QGroupBox('事件记录')
        logs = Q.QVBoxLayout(self.log_group)
        self.log = Q.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.log.setPlaceholderText('连接、采集、算法与注册事件')
        logs.addWidget(self.log)
        self.vertical.addWidget(self.log_group)
        self.vertical.setSizes([700, 160])
        layout.addWidget(self.vertical, 1)
        self.statusBar().showMessage('开始预览不保存；开始采集保存图像、结果和事件。算法独立启停。')
        self.escape = QtGui.QShortcut(QtGui.QKeySequence('Esc'), self)
        self.escape.activated.connect(lambda: self.set_preview_mode(False))

    def _controls(self):
        panel = Q.QWidget()
        col = Q.QVBoxLayout(panel)
        connection = Q.QGroupBox('设备连接')
        form = Q.QVBoxLayout(connection)
        self.port = Q.QComboBox()
        self.port.setEditable(True)
        form.addWidget(self.port)
        self.port_hint = Q.QLabel('请选择 Face Detect 算法 CDC 端口')
        self.port_hint.setWordWrap(True)
        self.port_hint.setObjectName('fieldHint')
        form.addWidget(self.port_hint)
        self.port.currentTextChanged.connect(self.update_port_hint)
        row = Q.QHBoxLayout()
        form.addLayout(row)
        self.refresh_button = self.button('刷新', self.refresh_ports, row)
        self.connect_button = self.button('连接', self.connect, row)
        self.disconnect_button = self.button('断开', lambda: self.disconnect(), row)
        col.addWidget(connection)
        self.refresh_ports()
        capture = Q.QGroupBox('采集与预览')
        form = Q.QVBoxLayout(capture)
        saved_output = self.settings.value('output', './face-captures')
        # Migrate the previous default while retaining explicitly chosen locations.
        if saved_output == str(Path.home() / 'face-captures'):
            saved_output = './face-captures'
        self.output = Q.QLineEdit(saved_output)
        self.output.setToolTip('相对路径以启动工具时的工作目录为基准；每次采集创建独立会话，预览不写磁盘')
        form.addWidget(self.output)
        self.choose_output = self.button('选择保存目录', self.choose_directory, form)
        self.start_button = self.button('开始采集', lambda: self.start_stream(True), form)
        self.preview_button = self.button('开始预览', lambda: self.start_stream(False), form)
        self.stop_button = self.button('停止采集 / 预览', self.stop_stream, form)
        self.record_label = Q.QLabel('未采集')
        self.record_label.setWordWrap(True)
        form.addWidget(self.record_label)
        col.addWidget(capture)
        algorithm = Q.QGroupBox('算法控制')
        form = Q.QVBoxLayout(algorithm)
        actions = Q.QHBoxLayout()
        form.addLayout(actions)
        self.algorithm_start = self.button('启动算法', lambda: self.command(p.START), actions)
        self.algorithm_stop = self.button('停止算法', self.stop_algorithm, actions)
        hint = Q.QLabel('算法关闭时仍可预览和采集画面。')
        hint.setWordWrap(True)
        hint.setObjectName('fieldHint')
        form.addWidget(hint)
        self.recognize_button = self.button('开始识别', lambda: self.begin_workflow('recognize'), form)
        col.addWidget(algorithm)
        self.business_group = Q.QGroupBox('门锁业务（上位机调度）')
        flow = Q.QFormLayout(self.business_group)
        self.policy_fields = []
        for label, value, maximum in [('最大处理帧数',self.default_max_frames,10000), ('假体确认帧数',8,10000),
                                      ('假体窗口帧数',10,10000), ('识别确认次数',2,10000),
                                      ('转头角度',15,29)]:
            box = NoWheelSpinBox()
            box.setRange(1, maximum)
            box.setValue(int(self.settings.value('flow/' + label, value)))
            box.setObjectName(label)
            flow.addRow(label, box)
            self.policy_fields.append(box)
        self.flow_status = Q.QLabel('等待业务开始')
        self.flow_status.setWordWrap(True)
        self.flow_status.setMinimumHeight(self.fontMetrics().lineSpacing() * 4)
        self.up_sign = Q.QComboBox()
        self.left_sign = Q.QComboBox()
        for combo in (self.up_sign, self.left_sign):
            combo.addItem('负角度', -1)
            combo.addItem('正角度', 1)
        self.up_sign.setCurrentIndex(1 if int(self.settings.value('flow/up_sign', 1)) == 1 else 0)
        self.left_sign.setCurrentIndex(1 if int(self.settings.value('flow/left_sign', 1)) == 1 else 0)
        flow.addRow('抬头方向校准', self.up_sign)
        flow.addRow('左转方向校准', self.left_sign)
        self.mute = Q.QCheckBox('语音静音')
        self.mute.toggled.connect(lambda value: self.speech.mute(value))
        flow.addRow(self.mute)
        col.addWidget(self.business_group)
        self.params = Q.QGroupBox('算法参数')
        form = Q.QFormLayout(self.params)
        hint = Q.QLabel('停止算法后可修改，可保持采集/预览；保存后下次启动算法生效，重启保留。')
        hint.setWordWrap(True)
        hint.setObjectName('fieldHint')
        form.addRow(hint)
        self.fields = []
        for i, (name, value) in enumerate(zip(p.CONFIG_NAMES, self.default_face_config)):
            box = NoWheelDoubleSpinBox()
            box.setDecimals(0 if i in (0, 1, 6) else 4)
            box.setRange(1 if i in (0, 1, 6) else 0, 480 if i == 6 else 180 if i == 4 else 16 if i in (0, 1) else 1)
            box.setSingleStep(1 if i in (0, 1, 4, 6) else .05)
            box.setValue(value)
            if i == 9:
                box.setObjectName('detectOutThreshold')
                box.setToolTip('同时设置 PARAM_DETECT_OUT_THRES 和 PARAM_DETECT_PROTHRES')
            form.addRow(name, box)
            self.fields.append(box)
        actions = Q.QHBoxLayout()
        form.addRow(actions)
        self.button('读取', lambda: self.command(p.GET_CONFIG), actions)
        self.button('保存', self.apply, actions)
        self.button('默认', lambda: self.command(p.DEFAULT_CONFIG), actions)
        col.addWidget(self.params)
        self.light_group = Q.QGroupBox('IR 补光')
        form = Q.QHBoxLayout(self.light_group)
        self.light = NoWheelSpinBox()
        self.light.setRange(0, 100)
        self.light.setValue(100)
        self.light.setSuffix(' %')
        form.addWidget(self.light)
        self.light_button = self.button('设置', lambda: self.command(p.IR, struct.pack('<I', self.light.value())), form)
        col.addWidget(self.light_group)
        col.addStretch()
        return panel

    def _results_panel(self):
        panel = Q.QWidget()
        col = Q.QVBoxLayout(panel)
        result = Q.QGroupBox('算法结果')
        form = Q.QFormLayout(result)
        self.result_labels = {}
        for key, label in [('mode', '处理状态'), ('frame', '会话 / 帧'), ('face', '人脸'),
                           ('bbox', '人脸框 xywh'),
                           ('live', '活体'), ('identity', '匹配 ID'), ('recognized', '业务确认'),
                           ('scores', '分数'), ('pose', '头姿'), ('attempt', '注册尝试'), ('track', '跟踪 / 特征'), ('filters', '过滤原因')]:
            value = Q.QLabel('--')
            value.setWordWrap(True)
            if key in ('pose','scores'):
                value.setMinimumHeight(self.fontMetrics().lineSpacing() * 3 + 4)
            value.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
            form.addRow(label, value)
            self.result_labels[key] = value
        col.addWidget(result)
        self.registry_group = Q.QGroupBox('人脸注册库')
        form = Q.QVBoxLayout(self.registry_group)
        self.register_button = self.button('在线注册', lambda: self.begin_workflow('register'), form)
        self.upload = self.button('从图片注册（活体必需）', self.register_image, form)
        self.cancel_button = self.button('取消业务', lambda: self.end_workflow('cancelled'), form)
        self.registry = Q.QListWidget()
        self.registry.setSelectionMode(Q.QAbstractItemView.SingleSelection)
        self.registry.setMinimumHeight(140)
        self.registry.currentItemChanged.connect(lambda *_: self.enable_controls())
        form.addWidget(self.registry)
        self.query = self.button('刷新人脸库', lambda: self.command(p.REGISTRY), form)
        self.delete = self.button('删除所选', self.delete_selected_face, form)
        self.clear = self.button('清空人脸库', self.clear_registry, form)
        col.addWidget(self.registry_group)
        col.addStretch()
        return panel

    def log_event(self, text):
        self.log.appendPlainText(f'[{datetime.now():%H:%M:%S}] {text}')

    def refresh_ports(self):
        from serial.tools import list_ports
        previous = self.port.currentText()
        ports = sorted(list_ports.comports(), key=lambda x: (x.vid != 0x2e3c, x.device))
        self.port.clear()
        self.port_details = {str(Path(port.device).resolve()): port for port in ports}
        for port in ports:
            self.port.addItem(port.device)
            self.port.setItemData(self.port.count() - 1, port.description, QtCore.Qt.ToolTipRole)
        if previous:
            self.port.setCurrentText(previous)

    def refresh_port_details(self):
        from serial.tools import list_ports
        self.port_details = {str(Path(port.device).resolve()): port for port in list_ports.comports()}

    def selected_port_info(self):
        return getattr(self, 'port_details', {}).get(str(Path(self.port.currentText()).resolve()))

    def update_port_hint(self):
        port = self.selected_port_info()
        if port and (port.vid, port.pid) == (0x1a86, 0x55d3):
            self.port_hint.setText('烧录 / 日志串口，不支持 CUP2；请选择 Face Detect 端口')
        elif port:
            self.port_hint.setText(port.description or '串口设备')
        else:
            self.port_hint.setText('请选择 Face Detect 算法 CDC 端口')

    def set_preview_mode(self, enabled):
        self.preview_mode = enabled
        for widget in (self.header, self.control_panel, self.log_group, self.footer,
                       self.stream_info, self.registry_group, self.statusBar()):
            widget.setVisible(not enabled)
        self.return_button.setVisible(enabled)
        # This changes presentation only; camera/algorithm/recorder stay untouched.

    def set_smooth(self, enabled):
        self.preview.smooth = enabled
        self.preview.update()

    def choose_directory(self):
        directory = Q.QFileDialog.getExistingDirectory(self, '选择采集保存目录', self.output.text())
        if directory:
            self.output.setText(directory)

    def submit(self, fn, done):
        if self.pending:
            return
        self.pending = (self.pool.submit(fn), done)
        self.enable_controls()

    def connect(self):
        if self.pending or self.client:
            return
        self.refresh_port_details()
        info = self.selected_port_info()
        if info and (info.vid, info.pid) == (0x1a86, 0x55d3):
            self.log_event('所选端口是烧录 / 日志串口，请选择 Face Detect CUP2 的 CDC 端口')
            self.update_port_hint()
            return
        port = self.port.currentText()
        cancel = threading.Event()
        self.connect_cancel = cancel
        self.connecting = True
        self.connection.setText('正在连接…（握手超时 3 秒）')
        self.log_event(f'正在连接 {port}，可点击“取消连接”中止')
        def work():
            c = Client(port, handshake_timeout=3, cancel_event=cancel)
            try:
                if not c.capabilities & p.CAP_SEPARATE_CAMERA:
                    raise RuntimeError('设备固件不支持独立采集控制，请更新 face-detect-demo 固件')
                config = c.command(p.GET_CONFIG, timeout=3)
                if cancel.is_set():
                    raise InterruptedError('已取消连接')
                c.cancel_event = None
                return c, config
            except Exception:
                c.close()
                raise
        def done(value):
            if cancel.is_set():
                value[0].close()
                raise InterruptedError('已取消连接')
            self.client, config = value
            self.width, self.height = self.client.width, self.client.height
            self.fields[6].setMaximum(self.height)
            self.state = 0
            self.capturing = False
            self.stream_mode = None
            self.minimum_session = 0
            self.clear_frames()
            self.notices.reset()
            self.connection.setText(f'已连接 · {port} · {self.width}×{self.height}')
            for box, value in zip(self.fields, p.CONFIG.unpack(config)):
                box.setValue(value)
            self.log_event('连接成功，摄像头和算法均已停止')
            self.command(p.REGISTRY)
        self.submit(work, done)

    def finish_recording(self, complete=False):
        recorder, self.recorder = self.recorder, None
        self.recording_session = None
        if recorder:
            recorder.close(complete)
            self.log_event(f'采集已保存：{recorder.path}' + ('' if recorder.complete else '（未完整结束）'))
        self.stream_mode = None
        self.record_label.setText('未采集')

    def disconnect(self):
        if self.connecting:
            self.connect_cancel.set()
            self.connection.setText('正在取消连接…')
            return
        c, self.client = self.client, None
        self.workflow = None
        self.workflow_preparing = False
        self.image_registration_pending = False
        self.frame_pending = None
        self.business_action = None
        self.frame_requested = False
        self.speech.player.stop()
        self.finish_recording(False)
        self.capturing = False
        self.clear_frames()
        self.notices.reset()
        if c:
            c.close()  # Unblock a pending transaction; its completion is discarded below.
        self.connection.setText('未连接')
        self.enable_controls()

    def command(self, mid, payload=b'', after=None):
        if not self.client or self.pending:
            return
        c = self.client
        def work():
            data = c.command(mid, payload)
            status = struct.unpack('<5I', c.command(p.STATUS))
            camera = struct.unpack('<I', c.command(p.CAMERA_STATUS))[0]
            return data, status, bool(camera)
        def done(value):
            if self.client is not c:
                return
            data, status, self.capturing = value
            self.state = status[0]
            self.minimum_session = status[1]
            if len(status) >= 5:
                self.light.setValue(max(0, min(100, status[4])))
            if mid == p.GET_CONFIG:
                for box, v in zip(self.fields, p.CONFIG.unpack(data)):
                    box.setValue(v)
            if mid == p.DEFAULT_CONFIG:
                for box, v in zip(self.fields, p.DEFAULTS):
                    box.setValue(v)
            if mid == p.REGISTRY:
                ids = struct.unpack('<' + 'I' * (len(data) // 4), data)
                if not ids or ids[0] != len(ids) - 1:
                    raise ValueError('invalid registry response')
                selected = self.selected_face_id()
                self.registry.clear()
                for ident in ids[1:]:
                    item = Q.QListWidgetItem(f'人脸 ID  {ident}')
                    item.setData(QtCore.Qt.UserRole, ident)
                    self.registry.addItem(item)
                    if ident == selected:
                        self.registry.setCurrentItem(item)
                if self.registry.currentItem() is None and self.registry.count():
                    self.registry.setCurrentRow(0)
            if mid in (p.START, p.STOP):
                self.clear_frames()
            self.log_event(COMMAND_NAMES.get(mid, f'命令 0x{mid:04x}') + '完成')
            if after:
                after()
        self.submit(work, done)

    def start_stream(self, record):
        if not self.client or self.pending:
            return
        if record:
            if not self.output.text().strip():
                self.log_event('请选择采集保存目录')
                return
            try:
                self.recorder = Recorder(self.output.text())
            except Exception as exc:
                self.log_event(str(exc))
                return
            self.settings.setValue('output', self.output.text())
        self.stream_mode = 'record' if record else 'preview'
        self.clear_frames()
        self.rate_start = time.monotonic()
        self.rate_frames = 0
        c = self.client
        def work():
            c.command(p.SUBSCRIBE, struct.pack('<I', 3))
            c.command(p.CAMERA_START)
            return struct.unpack('<5I', c.command(p.STATUS))
        def done(status):
            if self.client is not c:
                return
            self.minimum_session = status[1]
            self.light.setValue(max(0, min(100, status[4])))
            self.recording_session = status[1]
            self.capturing = True
            self.record_label.setText(f'录制中：{self.recorder.path}' if self.recorder else '预览中 · 不保存数据')
            self.log_event('开始采集并录制' if record else '开始预览（不保存）')
        self.submit(work, done)

    def stop_stream(self):
        if self.workflow:
            self.workflow.outcome = 'cancelled'
            self.command(p.STOP, after=lambda: self.command(p.CAMERA_STOP, after=self.finish_workflow))
        else:
            self.command(p.CAMERA_STOP, after=lambda: self.finish_recording(True))

    def stop_algorithm(self):
        if self.workflow:
            self.end_workflow('cancelled')
        else:
            self.command(p.STOP)

    def apply(self):
        try:
            data = p.checked_config([box.value() for box in self.fields], self.height)
        except ValueError as exc:
            self.log_event(str(exc))
            return
        self.command(p.SET_CONFIG, data)

    def selected_face_id(self):
        item = self.registry.currentItem()
        return item.data(QtCore.Qt.UserRole) if item is not None else None

    def delete_selected_face(self):
        ident = self.selected_face_id()
        if ident is not None:
            self.command(p.DELETE, struct.pack('<I', ident), after=lambda: self.command(p.REGISTRY))

    def clear_registry(self):
        if Q.QMessageBox.question(self, '清空人脸库', '删除设备上的全部人脸？') == Q.QMessageBox.Yes:
            self.command(p.DELETE, struct.pack('<I', 0xffffffff), after=lambda: self.command(p.REGISTRY))

    def register_image(self):
        name, _ = Q.QFileDialog.getOpenFileName(self, '选择注册图片', '', 'Images (*.png *.jpg *.jpeg *.bmp *.pgm)')
        if not name:
            return
        from PIL import Image, ImageOps
        try:
            with Image.open(name) as image:
                data = ImageOps.fit(image.convert('L'), (self.width, self.height)).tobytes()
            # Static results are visible even when realtime capture is stopped.
            self.command(p.SUBSCRIBE, struct.pack('<I', 3),
                         after=lambda: self._send_image_registration(data))
        except Exception as exc:
            self.log_event(str(exc))

    def _send_image_registration(self, data):
        self.image_registration_pending = True
        self.command(p.REGISTER_IMAGE, struct.pack('<HH', self.width, self.height) + data)

    def save_image(self):
        if self.gray is None:
            return
        frame_name = f'{self.last_key[1]:08d}.bmp' if self.last_key is not None else 'face.bmp'
        name, _ = Q.QFileDialog.getSaveFileName(self, '保存当前画面', frame_name, 'BMP (*.bmp)')
        if name:
            try:
                from PIL import Image
                with Image.frombytes('L', (self.width, self.height), self.gray) as image:
                    image.save(name, format='BMP')
            except OSError as exc:
                self.log_event(str(exc))

    def clear_frames(self):
        self.frame_requested = False
        self.images.clear()
        self.results.clear()
        self.gray = None
        self.last_key = None
        self.preview.image = None
        self.preview.face_box = None
        self.preview.update()
        for label in self.result_labels.values():
            label.setText('--')
        self.result_labels['mode'].setText('等待画面' if self.state else '算法已停止')

    def enable_controls(self):
        ready = self.client is not None and self.pending is None
        self.connect_button.setEnabled(self.client is None and self.pending is None)
        self.disconnect_button.setText('取消连接' if self.connecting else '断开')
        self.disconnect_button.setEnabled(self.connecting or self.client is not None)
        self.port.setEnabled(self.client is None and self.pending is None)
        self.refresh_button.setEnabled(self.client is None and self.pending is None)
        can_capture = ready and not self.capturing and self.state in (0, 2)
        self.start_button.setEnabled(can_capture)
        self.preview_button.setEnabled(can_capture)
        self.stop_button.setEnabled(ready and self.capturing and self.state != 4)
        self.output.setEnabled(not self.capturing and self.pending is None)
        self.choose_output.setEnabled(not self.capturing and self.pending is None)
        self.algorithm_start.setEnabled(ready and self.state == 0)
        self.algorithm_stop.setEnabled(ready and self.state != 0)
        active = self.workflow is not None
        self.register_button.setEnabled(ready and not active and self.state in (0, 2))
        self.recognize_button.setEnabled(ready and not active and self.state in (0, 2))
        for box in self.policy_fields:
            box.setEnabled(not active)
        self.up_sign.setEnabled(not active)
        self.left_sign.setEnabled(not active)
        self.cancel_button.setEnabled(ready and (active or self.state in (3, 4)))
        editable = ready and self.state == 0
        self.params.setEnabled(editable)
        self.upload.setEnabled(ready and self.state == 2 and not active)
        self.delete.setEnabled(editable and self.selected_face_id() is not None)
        self.clear.setEnabled(editable and self.registry.count() > 0)
        self.query.setEnabled(ready)
        supported = self.client is not None and bool(self.client.capabilities & 1)
        self.light_group.setVisible(supported)
        self.light_button.setEnabled(ready)
        camera = '录制中' if self.capturing and self.recorder else '预览中' if self.capturing else '未采集'
        state = STATE_NAMES[self.state] if self.state < len(STATE_NAMES) else str(self.state)
        self.stream_info.setText(f'摄像头 {camera} · 算法 {state}')

    def handle_event(self, f):
        if self.recorder and self.recording_session is not None:
            is_frame = f.message_id in (p.IMAGE, p.PREVIEW_IMAGE, p.RESULT)
            if not is_frame or struct.unpack_from('<I', f.payload)[0] >= self.recording_session:
                self.recorder.add(f)
        if f.message_id == p.STATE:
            self.state, session, count, drops, error = struct.unpack('<5I', f.payload)
            self.log_event(f'算法{STATE_NAMES[self.state]} · 人脸 {count} · 丢图 {drops}' + (f' · 错误 {error}' if error else ''))
            if error and self.workflow and not self.workflow.outcome:
                self.workflow.outcome = f'device_error:{error}'
                self.finish_workflow(False)
        elif f.message_id == p.CAMERA_STATE:
            self.capturing = bool(struct.unpack('<I', f.payload)[0])
            if not self.capturing and not self.pending:
                self.finish_recording(False)
        elif f.message_id == p.REGISTRATION:
            self.frame_requested = False
            if self.state == 4:
                self.state = 2  # Device restores CONTINUOUS before handling another command.
            session, status, ident, count, attempts = struct.unpack('<5I', f.payload)
            reason = p.ERRORS[status] if status < len(p.ERRORS) else str(status)
            self.log_event(f'注册：{reason} · ID {ident} · 库 {count} 人 · 尝试 {attempts}')
            self.registration_status = status
            cue = {0:'registered',6:'full',7:'timeout',9:'duplicate',10:'fake'}.get(status)
            if cue:
                self.speech.play(cue, terminal=True)
            text, tone = {
                0: (f'注册成功\nID {ident}', 'registered'),
                6: ('底库已满', 'warning'),
                7: ('执行超时', 'warning'),
                9: ('重复注册', 'warning'),
                10: ('活体未通过', 'warning'),
                11: ('已取消', 'neutral'),
            }.get(status, (f'注册失败\n{reason}', 'warning'))
            self.notices.show_notice('register', text, tone)
            if status == 10:
                self.notices.show_notice('fake', '非活体', 'danger')
            if self.image_registration_pending:
                self.image_registration_pending = False
                # Registration results arrive asynchronously. Query after the
                # current transaction so the new ID is visible automatically.
                self.business_action = lambda: self.command(p.REGISTRY)
        elif f.message_id == p.RESULT:
            r = p.parse_result(f.payload)
            key = (r['session'], r['frame'], r['static'])
            self.results[key] = r
            self.render(key)
        elif f.message_id in (p.IMAGE, p.PREVIEW_IMAGE):
            key, data = p.parse_image(f.payload)
            if struct.unpack_from('<2I', f.payload, 12) != (self.width, self.height):
                raise ValueError('图像尺寸与设备握手不符')
            self.rate_frames += 1
            if f.message_id == p.PREVIEW_IMAGE:
                self.show_frame(key, data, None)
            else:
                self.images[key] = data
                self.render(key)

    def tick(self):
        try:
            # Drain accepted events before completing STOP/closing the recorder.
            if self.client:
                for f in self.client.poll():
                    self.handle_event(f)
            if self.frame_pending and self.frame_pending[1].done():
                client, future = self.frame_pending
                self.frame_pending = None
                if self.client is client:
                    try:
                        future.result()
                    except Exception:
                        # A rejected/lost frame command leaves its credit unknown.
                        # Close the transport so the device releases this session.
                        self.disconnect()
                        raise
            if self.pending and self.pending[0].done():
                future, done = self.pending
                self.pending = None
                if self.connecting:
                    self.connecting = False
                    self.connection.setText('未连接')
                done(future.result())
            for cache in (self.images, self.results):
                while len(cache) > 8:
                    cache.popitem(last=False)
            elapsed = time.monotonic() - self.rate_start
            if elapsed >= 1:
                self.rate_info.setText(f'接收 {self.rate_frames / elapsed:.1f} 帧/秒')
                self.rate_frames = 0
                self.rate_start = time.monotonic()
            if self.recorder and self.recorder.error:
                raise self.recorder.error
        except Exception as exc:
            self.log_event(f'错误：{exc}')
            self.statusBar().showMessage(str(exc), 10000)
            if self.recorder:
                self.finish_recording(False)
            if self.workflow:
                # A failed transaction invalidates our frame/commit knowledge.
                # Closing DTR lets the firmware stop safely, even mid-operation.
                self.disconnect()
                self.state = 0
            if self.client and self.client.error:
                client, self.client = self.client, None
                client.close()
                self.capturing = False
                self.state = 0
                self.connection.setText('连接已断开')
                self.clear_frames()
            elif not self.capturing:
                self.stream_mode = None
        if self.client and self.pending is None:
            if self.business_action:
                action, self.business_action = self.business_action, None
                action()
            elif self.frame_pending is None and self.state in (2, 3, 4) and (self.capturing or self.state == 4) and not self.frame_requested and not (self.workflow and self.workflow.outcome):
                self.request_frame()
            elif self.frame_requested and time.monotonic() - self.frame_requested_at > 10:
                self.log_event('等待完整图像/结果超时，结束业务')
                self.end_workflow('timeout')
        self.enable_controls()

    def begin_workflow(self, mode):
        if not self.client or self.pending or self.workflow:
            return
        try:
            policy = Policy(*[box.value() for box in self.policy_fields],
                            up_sign=self.up_sign.currentData(), left_sign=self.left_sign.currentData())
            if mode == 'register' and policy.pose_degrees >= self.fields[4].value():
                raise ValueError('注册转头角度须小于算法头姿上限')
            self.finish_recording(True)
            self.recorder = Recorder(self.output.text(), dict(protocol='2.2', width=self.width,
                                      height=self.height, mode=mode, policy=policy.__dict__))
        except (ValueError, OSError) as exc:
            self.log_event(str(exc))
            return
        self.workflow = Workflow(mode, policy, self.fields[2].value())
        self.workflow_preparing = True
        self.notices.reset()
        self.notices.show_notice(mode, '开始注册' if mode == 'register' else '开始识别')
        for box in self.policy_fields:
            self.settings.setValue('flow/' + box.objectName(), box.value())
        self.settings.setValue('flow/up_sign', policy.up_sign)
        self.settings.setValue('flow/left_sign', policy.left_sign)
        c = self.client
        def work():
            c.command(p.STOP)
            c.command(p.SUBSCRIBE, struct.pack('<I', 3))
            c.command(p.CAMERA_START)
            c.command(p.START)
            if mode == 'register':
                c.command(p.REGISTER)
            return struct.unpack('<5I', c.command(p.STATUS))
        def done(status):
            if self.client is not c:
                return
            self.state, self.minimum_session = status[:2]
            self.light.setValue(max(0, min(100, status[4])))
            self.workflow_preparing = False
            self.recording_session = status[1]
            self.capturing = True
            self.clear_frames()
            self.recorder.add(dict(event='begin', **self.workflow.snapshot()))
            self.record_label.setText(f'业务录制：{self.recorder.path}')
            self.speech.play('register_start' if mode == 'register' else 'recognize_start', terminal=True)
        self.submit(work, done)

    def request_frame(self):
        if not self.client or self.pending or self.frame_pending or self.frame_requested:
            return
        c = self.client
        self.frame_requested = True
        self.frame_requested_at = time.monotonic()
        # Use the same single-worker executor to preserve command ordering, but
        # do not lock user controls for the routine request made on every frame.
        self.frame_pending = (c, self.pool.submit(lambda: c.command(p.NEXT_FRAME)))

    def advance_workflow(self, r):
        flow = self.workflow
        if not flow or flow.outcome or self.workflow_preparing or r['static']:
            return
        previous_stage = flow.stage
        outcome = flow.consume(r)
        snapshot = flow.snapshot()
        if self.recorder:
            self.recorder.add(dict(event='frame', session=r['session'], frame=r['frame'],
                                   events=flow.events, **snapshot))
        guide = Workflow.poses[min(flow.stage, 3)] if flow.mode == 'register' else ''
        label = {'up':'请向上转头','left':'请向左转头','down':'请向下转头','right':'请向右转头'}.get(guide,'识别中')
        self.flow_status.setText(f"{label} · {flow.pose_frame_cnt if flow.mode == 'register' else flow.frame_cnt}/{flow.policy.max_frames} 帧\n"
                                f"track {flow.track_id} · 跟踪 {flow.track_cnt} · 假体 {flow.fake_cnt} · 确认 {flow.confirm_cnt}")
        if guide:
            axis = 'Pitch' if guide in ('up','down') else 'Yaw'
            sign = flow.policy.up_sign if guide == 'up' else -flow.policy.up_sign if guide == 'down' else \
                   flow.policy.left_sign if guide == 'left' else -flow.policy.left_sign
            operator = '≥' if sign > 0 else '≤'
            self.flow_status.setText(f"{label}（第 {min(flow.stage+1,4)}/4 步，轻转并稍停） · {flow.pose_frame_cnt}/{flow.policy.max_frames} 帧\n"
                                    f"当前 {axis} {r[axis.lower()]:+.1f}°，目标 {operator} {sign*flow.policy.pose_degrees:+.0f}°\n"
                                    f"活体 {'通过' if r['is_live'] else '等待'} · 特征 {'有效' if r['feature_valid'] else '等待'} · track {flow.track_id}")
        stage_changed = flow.mode == 'register' and flow.stage != previous_stage
        if stage_changed and not outcome:
            # Stage completion is a boundary event. Refresh the card here so
            # the next pose is visible immediately, even if the next frame is
            # delayed or its audio cue is still playing.
            self.notices.show_notice('register', label)
        if outcome == 'commit':
            self.notices.show_notice('register', '正在保存注册')
            token = struct.pack('<IIi', r['session'], r['frame'], r['track_id'])
            self.business_action = lambda: self.command(p.COMMIT_REGISTER, token, after=self.finish_workflow)
        elif outcome:
            if outcome == 'recognized':
                self.notices.show_notice('recognize', f"识别通过\nID {r['id']}", 'success')
            else:
                self.notices.show_notice(flow.mode, '执行超时', 'warning')
            self.business_action = lambda: self.end_workflow(outcome)
        else:
            # Categories update independently: a pose warning or audio already
            # playing must not hide the current registration direction.
            if guide and not stage_changed:
                self.notices.show_notice('register', label)
            if 'fake' in flow.events:
                self.notices.show_notice('fake', '非活体', 'danger')
                self.speech.play('fake', terminal=True)
            elif r['face_too_small']:
                self.speech.play('too_far')
            elif r['eyes_filtered']:
                self.speech.play('eyes')
            elif r['head_pose_filtered'] and self._registration_requires_front_pose():
                self.speech.play('pose')
            elif r['has_face'] and (r['w'] >= self.width * .9 or r['h'] >= self.height * .9):
                self.speech.play('too_close')
            elif guide:
                self.speech.play(guide)

    def _registration_requires_front_pose(self):
        """Only the first registration action needs a frontal-pose hint."""
        return not (self.workflow and self.workflow.mode == 'register' and self.workflow.stage > 0)

    def end_workflow(self, outcome):
        if not self.client or self.pending:
            return
        reason = {'recognized':0, 'timeout':7, 'cancelled':11}.get(outcome, 11)
        if self.workflow:
            self.workflow.outcome = outcome
        if outcome in ('timeout', 'cancelled'):
            category = self.workflow.mode if self.workflow else ('register' if self.state in (3, 4) else 'recognize')
            self.notices.show_notice(category, '执行超时' if outcome == 'timeout' else '已取消',
                                     'warning' if outcome == 'timeout' else 'neutral')
        self.frame_requested = False
        self.command(p.END, struct.pack('<I', reason), after=self.finish_workflow)
        if outcome in ('recognized', 'timeout'):
            self.speech.play(outcome, terminal=True)

    def finish_workflow(self, complete=True):
        flow, self.workflow = self.workflow, None
        self.workflow_preparing = False
        self.business_action = None
        self.frame_requested = False
        self.clear_frames()
        if flow and self.recorder:
            if flow.outcome == 'commit':
                flow.outcome = p.ERRORS[getattr(self, 'registration_status', 8)]
            self.recorder.add(dict(event='end', **flow.snapshot()))
            self.recorder.metadata['outcome'] = flow.outcome
        self.finish_recording(complete)
        outcome = str(flow.outcome) if flow else 'cancelled'
        label = {'recognized':'识别通过','timeout':'执行超时','cancelled':'已取消'}.get(outcome,outcome)
        self.flow_status.setText('业务结束：' + label)
        if outcome.startswith('device_error:'):
            self.notices.show_notice('abnormal', '设备异常', 'warning')
        if flow and flow.mode == 'register' and self.client and self.pending is None:
            self.command(p.REGISTRY)

    def render(self, key):
        if key in self.images and key in self.results:
            self.show_frame(key, self.images.pop(key), self.results.pop(key))

    def show_frame(self, key, gray, result):
        if key[0] < self.minimum_session:
            return
        if self.last_key is not None and key[:2] <= self.last_key[:2]:
            return
        self.last_key = key
        self.gray = gray
        # Keep pixels raw; LiveView draws the box after scaling the image.
        image = QtGui.QImage(gray, self.width, self.height, self.width, QtGui.QImage.Format_Grayscale8).copy()
        if result:
            self.frame_requested = False
            if result['has_face'] and not result['det_lost_cnt']:
                warning = ('人脸过远' if result['face_too_small'] else
                           '眼部遮挡' if result['eyes_filtered'] else
                           '请正视摄像头' if result['head_pose_filtered'] and self._registration_requires_front_pose() else
                           '人脸过近' if result['w'] >= self.width * .9 or result['h'] >= self.height * .9 else None)
                if warning:
                    self.notices.show_notice('abnormal', warning, 'warning')
            self.advance_workflow(result)
            if result['static'] and (result['attempt'] >= 16 or
                    (result['feature_valid'] and result['is_live'] and result['face_score'] >= .7)):
                # Flash commit and the terminal event can follow the image.
                # Do not enqueue a spurious NEXT_FRAME during that interval.
                self.frame_requested = True
                self.frame_requested_at = time.monotonic()
        self.preview.face_box = None
        if result and result['has_face'] and result['w'] > 0 and result['h'] > 0:
            self.preview.face_box = (
                QtCore.QRectF(result['x'], result['y'], result['w'], result['h']),
                QtGui.QColor('#80d6a7' if self.workflow and self.workflow.outcome == 'recognized' else '#ffcc66'),
                result['face_score'])
        self.preview.image = image
        self.preview.update()
        labels = self.result_labels
        labels['frame'].setText(f'{key[0]} / {key[1]}')
        if result is None:
            for name in ('face', 'bbox', 'live', 'identity', 'recognized', 'scores', 'pose', 'attempt'):
                labels[name].setText('--')
            labels['mode'].setText('算法关闭 · 仅摄像头画面')
        else:
            r = result
            labels['mode'].setText('静态输入 · 同帧结果' if key[2] else '实时输入 · 同帧结果')
            labels['face'].setText('检测到人脸' if r['has_face'] else '未检测到人脸')
            labels['bbox'].setText(f"x={r['x']}  y={r['y']}  w={r['w']}  h={r['h']}")
            labels['live'].setText('通过' if r['live_status'] == 1 else '未通过')
            labels['identity'].setText(str(r['id']) if r['matched'] else '未匹配')
            labels['recognized'].setText('已通过' if self.workflow and self.workflow.outcome == 'recognized'
                                         else '待确认' if self.workflow else '未发起业务')
            labels['scores'].setText(f"人脸 {r['face_score']:.3f}\n比对 {r['score']:.3f}\n真人 {r['real']:.3f} / 假人 {r['fake']:.3f}")
            labels['pose'].setText(f"Yaw {r['yaw']:.1f}\nPitch {r['pitch']:.1f} / Roll {r['roll']:.1f}")
            labels['attempt'].setText(str(r['attempt']))
            labels['track'].setText(f"{r['track_id']} · 有效特征 {r['feature_valid']} · {r['feature_dim']} 维")
            names = {'face_too_small':'人脸过远', 'confidence_filtered':'关键点置信度',
                     'head_pose_filtered':'请正视摄像头', 'eyes_filtered':'眼部遮挡', 'live_filterd':'活体未通过'}
            labels['filters'].setText(' / '.join(text for field,text in names.items()
                                                 if r[field] and (field != 'head_pose_filtered' or
                                                                  self._registration_requires_front_pose())) or '--')

    def closeEvent(self, event):
        self.timer.stop()
        self.speech.player.stop()
        if self.connect_cancel is not None:
            self.connect_cancel.set()
        # Close transport first to unblock an outstanding command.
        if self.client:
            self.client.close()
        self.pool.shutdown(wait=True, cancel_futures=True)
        if self.pending:
            future, _ = self.pending
            if not future.cancelled() and not future.exception():
                value = future.result()
                if isinstance(value, tuple) and value and isinstance(value[0], Client):
                    value[0].close()
        self.finish_recording(False)
        event.accept()


def main():
    app = Q.QApplication(sys.argv)
    app.setStyle('Fusion')
    window = Window()
    window.show()
    sys.exit(app.exec())
