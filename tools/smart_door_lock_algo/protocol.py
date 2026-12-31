"""Smart Door Lock Algorithm Lab wire codec.

The first venusa image reuses the validated CUP2 2.2 transport from the face
demo. This module keeps the new host-tool API while matching that deployed
firmware exactly.
"""
from dataclasses import dataclass
import math
import struct

HEADER = struct.Struct('<4sHHII')
MAGIC = b'CUP2'
VERSION = 0x00020002
MAX_PAYLOAD = 320 * 1024

HELLO = 0x0100
STATUS = 0x0101
MEMORY_STATUS = 0x014E
CAP_MEMORY_STATUS = 1 << 17
CAP_ALGORITHM_VERSIONS = 1 << 18
ALGORITHM_VERSIONS = 0x014F


def parse_algorithm_versions(body, *, palm_supported=True):
    """Decode the two NUL-terminated, zero-padded 64-byte algorithm package IDs."""
    if len(body) != 128:
        raise ValueError('invalid algorithm versions response length')
    versions = []
    for offset in (0, 64):
        field = body[offset:offset + 64]
        value, separator, padding = field.partition(b'\0')
        if (not separator or (not value and (offset == 0 or palm_supported)) or
                any(padding) or any(c < 33 or c > 126 for c in value)):
            raise ValueError('invalid algorithm version')
        versions.append(value.decode('ascii'))
    return tuple(versions)


SUBSCRIBE = 0x0102
CAMERA_START = 0x0106
CAMERA_STOP = 0x0107
CAMERA_STATUS = 0x0108
START_ALGORITHM = 0x0104
STOP_ALGORITHM = 0x0105
NEXT_FRAME = 0x0118
PALM_START = 0x0130
PALM_STOP = 0x0131
GET_PALM_CONFIG = 0x0132
SET_PALM_CONFIG = 0x0133
GET_CONFIG = 0x0120
SET_CONFIG = 0x0121
DEFAULT_CONFIG = 0x0122
# Extended face config: the legacy 40-byte prefix plus a u32 frame interval.
GET_CONFIG_EXT = 0x0123
SET_CONFIG_EXT = 0x0124
# Cascade liveness and paper detection: the unchanged 44-byte prefix plus 28 bytes.
GET_CONFIG_EXT2 = 0x0125
SET_CONFIG_EXT2 = 0x0126
GET_ROTATION = 0x014B
SET_ROTATION = 0x014C
CAP_ALGORITHM_ROTATION = 1 << 10


def encode_rotation(degrees):
    """Camera clockwise mounting angle, identical to vendor input orientation."""
    if type(degrees) is not int or degrees not in (0, 90, 180, 270):
        raise ValueError('摄像头角度必须为 0/90/180/270')
    return struct.pack('<I', degrees)


def decode_rotation(payload):
    value, = struct.unpack('<I', payload)
    encode_rotation(value)
    return value


CAP_FACE_RECOG_BLOCK = 1 << 8
CAP_FACE_CONFIG_EXT2 = 1 << 19
CAP_FACE_DETAILS = 1 << 20
SET_FACE_DETAILS = 0x0150


def encode_face_details(enabled):
    """Encode the opt-in result tail as exactly one unsigned 0/1 word."""
    if type(enabled) is not int or enabled not in (0, 1):
        raise ValueError('face details must be 0 or 1')
    return struct.pack('<I', enabled)


FACE_CONFIG_EXT = struct.Struct('<IIffffIfffI')
FACE_CONFIG_EXT2 = struct.Struct('<IIffffIfffIffIffff')
DEFAULT_RECOG_BLOCK_SIZE = 5
# Product defaults; keep in sync with apps/smart-door-lock-algo-demo/src/config.c.
DEFAULT_FACE_CONFIG = (3, 3, .9, .7, 30., 0., 50, 0., .9, .5)
# cascade_thr, cascade_hi, paper_enable, paper_out_thres, paper_prothres,
# paper_nms_thres, paper_pixesize.
DEFAULT_FACE_CONFIG_EXT2 = (.865, .95, 1, .65, .5, .5, 14.)


def checked_face_config(values, recog_block_size, height=240):
    from tools.face_detect.protocol import checked_config
    if type(recog_block_size) is not int or not 1 <= recog_block_size <= 0x7fffffff:
        raise ValueError('识别输出间隔必须为 1..2147483647 的整数帧数')
    return checked_config(values, height) + struct.pack('<I', recog_block_size)


def decode_face_config(payload, extended=False):
    from tools.face_detect.protocol import CONFIG
    if extended:
        values = FACE_CONFIG_EXT.unpack(payload)
        if not 1 <= values[-1] <= 0x7fffffff:
            raise ValueError('设备返回的识别输出间隔无效')
        return values[:-1], values[-1]
    return CONFIG.unpack(payload), DEFAULT_RECOG_BLOCK_SIZE


def _checked_face_config_ext2_tail(cascade_thr, cascade_hi, paper_enable,
                                   paper_out_thres, paper_prothres,
                                   paper_nms_thres, paper_pixesize):
    cascade_thr = checked_threshold(cascade_thr, '级联活体下限')
    cascade_hi = checked_threshold(cascade_hi, '级联活体上限')
    if cascade_thr > cascade_hi:
        raise ValueError('级联活体下限不能高于上限')
    if type(paper_enable) is not int or paper_enable not in (0, 1):
        raise ValueError('纸张检测开关必须为整数 0 或 1')
    paper_out_thres = checked_threshold(paper_out_thres, '纸张输出阈值')
    paper_prothres = checked_threshold(paper_prothres, '纸张置信度阈值')
    paper_nms_thres = checked_threshold(paper_nms_thres, '纸张 NMS 阈值')
    paper_pixesize = float(paper_pixesize)
    if not math.isfinite(paper_pixesize) or paper_pixesize <= 0:
        raise ValueError('纸张最小尺寸必须为有限正数')
    return (cascade_thr, cascade_hi, paper_enable, paper_out_thres,
            paper_prothres, paper_nms_thres, paper_pixesize)


def checked_face_config_ext2(values, recog_block_size, cascade_thr, cascade_hi,
                             paper_enable, paper_out_thres, paper_prothres,
                             paper_nms_thres, paper_pixesize, height=240):
    """Encode all seven EXT2 parameters, retaining the exact legacy prefix."""
    tail = _checked_face_config_ext2_tail(
        cascade_thr, cascade_hi, paper_enable, paper_out_thres, paper_prothres,
        paper_nms_thres, paper_pixesize)
    return checked_face_config(values, recog_block_size, height) + struct.pack('<ffIffff', *tail)


def decode_face_config_ext2(payload):
    """Decode exactly 72 bytes into legacy values, interval, and seven parameters."""
    values = FACE_CONFIG_EXT2.unpack(payload)
    block_size = values[10]
    if not 1 <= block_size <= 0x7fffffff:
        raise ValueError('设备返回的识别输出间隔无效')
    tail = _checked_face_config_ext2_tail(*values[11:])
    return values[:10], block_size, tail


GET_CAMERA_CAPS = 0x0128
GET_CAMERA_CONTROLS = 0x0129
SET_CAMERA_CONTROL = 0x012A
RESET_CAMERA_CONTROLS = 0x012B
GET_CAMERA_REG_CAPS = 0x012C
CAMERA_REG_READ = 0x012D
CAMERA_REG_WRITE = 0x012E
GET_MEASURE_WINDOW = 0x0134
SET_MEASURE_WINDOW = 0x0135
GET_CAMERA_FPS = 0x0136
SET_CAMERA_FPS = 0x0137
GET_CAMERA_TIMING_CAPS = 0x0138
GET_IMAGE_TUNING = 0x013B
SET_IMAGE_TUNING = 0x013C
GET_TUNING_PROFILE = 0x0153
SET_TUNING_PROFILE = 0x0154
GET_IMAGE_TUNING_CONFIG = 0x0155
SET_IMAGE_TUNING_CONFIG = 0x0156
TUNING_PROFILE_LEVELS = 9
TUNING_PROFILE_STRUCT = struct.Struct('<9I')
DEFAULT_TUNING_PROFILE = (40, 60, 90, 135, 200, 300, 450, 660, 960)


def encode_tuning_profile(values):
    try:
        values = tuple(values)
    except TypeError as exc:
        raise ValueError('曝光档位必须为九个整数') from exc
    if (len(values) != TUNING_PROFILE_LEVELS or
            any(type(value) is not int or not 1 <= value <= 4095 for value in values)):
        raise ValueError('九档曝光行数必须为 1..4095 的整数')
    return TUNING_PROFILE_STRUCT.pack(*values)


def decode_tuning_profile(payload):
    if len(payload) != TUNING_PROFILE_STRUCT.size:
        raise ValueError('九档曝光响应长度无效')
    values = TUNING_PROFILE_STRUCT.unpack(payload)
    if any(not 1 <= value <= 4095 for value in values):
        raise ValueError('设备返回的九档曝光行数无效')
    return values

GET_EXPOSURE_MODE = 0x013D
SET_EXPOSURE_MODE = 0x013E
REGISTER_IMAGE = 0x0116
REGISTER_IMAGE_CHUNK = 0x0152
IMAGE_CHUNK_HEADER = struct.Struct('<HHII')
IMAGE_CHUNK_MAX_DATA = 3840
BIO_BEGIN = 0x0140
CMD_BIO_BEGIN_BOTH = 0x0151
CAP_BIO_BOTH = 1 << 21
CAP_BIO_FACE_FIRST_PALM = 1 << 22
CAP_IMAGE_UPLOAD_CHUNKED = 1 << 23
CAP_BIO_PALM_FIRST_FACE = 1 << 24
BIO_CANCEL = 0x0141
BIO_REGISTRY = 0x0143
BIO_DELETE = 0x0144
BIO_INITIALIZE = 0x0145
BIO_STORAGE = 0x0146
BIO_WORKFLOW = 0x0240
BIO_PAPER_ATTACK = 1 << 3

PREVIEW_IMAGE = 0x0206
FACE_RESULT = 0x0200
FACE_SCENE = 0x0207
IMAGE_TUNING = 0x0208
CAP_IMAGE_TUNING = 1 << 13
CAP_IMAGE_TUNING_CONTROL = 1 << 15
CAP_FIXED_EXPOSURE = 1 << 16
CAP_TUNING_PROFILE = 1 << 25
IMAGE_TUNING_PAYLOAD = struct.Struct("<11Ii6I")  # Original 72-byte prefix.
IMAGE_TUNING_BRIGHTNESS = struct.Struct("<2I")
SCENE_IMAGE = 0x014D
CAP_FACE_SCENE = 1 << 12
SUB_FACE_SCENE = 1 << 2
SCENE_VALID = 1
FACE_SCENE_PAYLOAD = struct.Struct("<5Ii8I")
PALM_RESULT = 0x0211
PALM_IMAGE = 0x0212
FRAME_STATUS = 0x0204
ALGORITHM_STATE = 0x0204
CAMERA_STATE = 0x0205
DIAGNOSTIC_EVENT = 0x0204

FLAG_RESPONSE = 1
FLAG_EVENT = 2
FLAG_ERROR = 4

# CUP2 2.2 capability bits emitted by the current firmware.
CAP_LIGHT = 1 << 0
CAP_SEPARATE_CAMERA = 1 << 1
CAP_HOST_FLOW = 1 << 2
CAP_PALM = 1 << 3
CAP_DEVICE_WORKFLOW = 1 << 4
CAP_CAMERA_CONTROLS = 1 << 5
CAP_CAMERA_REGISTERS = 1 << 6
CAP_CAMERA_MEASURE_WINDOW = 1 << 11
CAP_CAMERA_TIMING = 1 << 9

CAMERA_BRIGHTNESS = 1
CAMERA_CONTRAST = 2
CAMERA_SHARPNESS = 3
CAMERA_EXPOSURE = 4
EXPOSURE_AUTO = 0
EXPOSURE_FIXED = 1
EXPOSURE_MODE_REQUEST = struct.Struct('<2I')
EXPOSURE_MODE_RESPONSE = struct.Struct('<5I')


def encode_exposure_mode(mode, lines):
    if (type(mode) is not int or mode not in (EXPOSURE_AUTO, EXPOSURE_FIXED) or
            type(lines) is not int or not 0 <= lines <= 4095 or
            (mode == EXPOSURE_AUTO and lines != 0)):
        raise ValueError('曝光模式或曝光行数无效')
    return EXPOSURE_MODE_REQUEST.pack(mode, lines)


def parse_exposure_mode(payload):
    if len(payload) != EXPOSURE_MODE_RESPONSE.size:
        raise ValueError('曝光模式响应长度无效')
    mode, fixed, actual, maximum, fps = EXPOSURE_MODE_RESPONSE.unpack(payload)
    if mode not in (EXPOSURE_AUTO, EXPOSURE_FIXED) or not 0 <= fixed <= 4095 or not 0 <= actual <= 4095 or not 1 <= maximum <= 4095 or not 1 <= fps <= 120:
        raise ValueError('曝光模式响应数值无效')
    if (mode == EXPOSURE_AUTO and fixed != 0) or (mode == EXPOSURE_FIXED and not 1 <= fixed <= maximum):
        raise ValueError('曝光模式与固定行数不匹配')
    return {'mode': mode, 'fixed_lines': fixed, 'actual_lines': actual,
            'max_lines': maximum, 'fps': fps}

CAMERA_CONTROL_DESC = struct.Struct('<IIiiiii')
CAMERA_REG_CAPS_HEADER = struct.Struct('<6I')
CAMERA_RAW_CONTROL_DESC = struct.Struct('<6I')
CAMERA_REG_REQUEST = struct.Struct('<6I')
CAMERA_REG_RESPONSE = struct.Struct('<6I')

REG_FORMAT_NAMES = (
    '8Addr8Data', '16Addr8Data', '16Addr16Data',
    '32Addr8Data', '32Addr16Data', '32Addr32Data')
REG_TIMING_IMMEDIATE = 0
CAMERA_FPS_OPTIONS = (24, 20, 15, 12, 10, 8, 6)

MEASURE_WINDOW_RESPONSE = struct.Struct('<I')

def encode_measure_window_enabled(enabled):
    if type(enabled) is not bool:
        raise ValueError('measure window enabled must be bool')
    return MEASURE_WINDOW_RESPONSE.pack(1 if enabled else 0)

def decode_measure_window_enabled(payload):
    if len(payload) != MEASURE_WINDOW_RESPONSE.size:
        raise ValueError('invalid measure window response')
    value, = MEASURE_WINDOW_RESPONSE.unpack(payload)
    if value not in (0, 1):
        raise ValueError('invalid measure window state')
    return bool(value)

def encode_camera_fps(fps):
    if type(fps) is not int or not 1 <= fps <= 120:
        raise ValueError('camera fps must be an integer in 1..120')
    return struct.pack('<I', fps)

def decode_camera_fps(payload):
    if len(payload) != 4:
        raise ValueError('invalid camera fps response')
    fps, = struct.unpack('<I', payload)
    if not 1 <= fps <= 120:
        raise ValueError('invalid camera fps')
    return fps

CAMERA_TIMING_HEADER = struct.Struct('<3I')
CAMERA_TIMING_ENTRY = struct.Struct('<3I')

def parse_camera_timing_caps(payload):
    if len(payload) < CAMERA_TIMING_HEADER.size:
        raise ValueError('invalid camera timing capability payload')
    xclk, current, count = CAMERA_TIMING_HEADER.unpack_from(payload)
    expected = CAMERA_TIMING_HEADER.size + count * CAMERA_TIMING_ENTRY.size
    if len(payload) != expected or count > 32:
        raise ValueError('invalid camera timing capability payload size')
    entries = tuple(CAMERA_TIMING_ENTRY.unpack_from(payload, CAMERA_TIMING_HEADER.size + i * CAMERA_TIMING_ENTRY.size)
                    for i in range(count))
    return {'xclk_hz': xclk, 'current_fps': current,
            'entries': tuple({'fps': fps, 'actual_fps_x100': actual, 'vblank': vb}
                             for fps, actual, vb in entries)}

@dataclass(frozen=True)
class CameraControl:
    control_id: int
    flags: int
    minimum: int
    maximum: int
    step: int
    default: int
    current: int

    @property
    def supported(self):
        return bool(self.flags & 1)

    @property
    def runtime_writable(self):
        return bool(self.flags & 2)

@dataclass(frozen=True)
class CameraRawControl:
    control_id: int
    page: int
    register: int
    flags: int
    minimum: int
    maximum: int

    @property
    def supported(self):
        return bool(self.flags & 1)

    @property
    def manual_ee(self):
        return bool(self.flags & 2)

@dataclass(frozen=True)
class CameraRegisterCaps:
    format_mask: int
    sensor_index: int
    slave_addr: int
    page_select_reg: int
    page_mask: int
    raw_controls: tuple

    def supports_format(self, format_id):
        return 0 <= format_id < len(REG_FORMAT_NAMES) and bool(self.format_mask & (1 << format_id))

def parse_camera_register_caps(payload):
    if len(payload) < CAMERA_REG_CAPS_HEADER.size:
        raise ValueError('invalid camera register capability payload')
    header = CAMERA_REG_CAPS_HEADER.unpack_from(payload)
    count = header[5]
    expected = CAMERA_REG_CAPS_HEADER.size + count * CAMERA_RAW_CONTROL_DESC.size
    if len(payload) != expected:
        raise ValueError('invalid camera register capability payload size')
    controls = tuple(CameraRawControl(*CAMERA_RAW_CONTROL_DESC.unpack_from(
        payload, CAMERA_REG_CAPS_HEADER.size + i * CAMERA_RAW_CONTROL_DESC.size))
                      for i in range(count))
    return CameraRegisterCaps(*header[:5], controls)

def encode_camera_register_request(format_id, timing, slave_addr, page, register, value=0):
    values = (format_id, timing, slave_addr, page, register, value)
    if format_id < 0 or format_id >= len(REG_FORMAT_NAMES) or timing != REG_TIMING_IMMEDIATE:
        raise ValueError('invalid camera register format or timing')
    if any(value < 0 or value > 0xffffffff for value in values):
        raise ValueError('invalid camera register request')
    return CAMERA_REG_REQUEST.pack(*values)

def parse_camera_register_response(payload):
    if len(payload) != CAMERA_REG_RESPONSE.size:
        raise ValueError('invalid camera register response')
    return CAMERA_REG_RESPONSE.unpack(payload)

def parse_camera_controls(payload):
    if len(payload) % CAMERA_CONTROL_DESC.size:
        raise ValueError('invalid camera control payload size')
    return tuple(CameraControl(*CAMERA_CONTROL_DESC.unpack_from(payload, i))
                  for i in range(0, len(payload), CAMERA_CONTROL_DESC.size))

def encode_camera_control(control_id, value):
    if control_id <= 0 or control_id > 0xffffffff or value < -0x80000000 or value > 0x7fffffff:
        raise ValueError('invalid camera control')
    return struct.pack('<Ii', control_id, value)

def encode_image_tuning_enabled(enabled):
    if type(enabled) is not bool:
        raise ValueError('自动调节开关必须为布尔值')
    return struct.pack('<I', int(enabled))

def decode_image_tuning_enabled(payload):
    if len(payload) != 4:
        raise ValueError('invalid image tuning control payload')
    value, = struct.unpack('<I', payload)
    if value > 1:
        raise ValueError('invalid image tuning control value')
    return bool(value)

ALGO_FACE = 1
ALGO_PALM = 2
ALGO_BOTH = 3

STATUS_OK = 0
STATUS_INVALID = 1
STATUS_UNSUPPORTED = 2
STATUS_BUSY = 3
STATUS_BAD_STATE = 4
STATUS_IO = 5
STATUS_TIMEOUT = 7
STATUS_INTERNAL = 8
STATUS_VERSION = 12

ERRORS = ('成功', '参数错误', '不支持', '忙碌', '状态错误', '存储或设备错误',
          '保留', '超时', '内部错误', '保留', '保留', '保留', '协议版本不匹配')

@dataclass(frozen=True)
class Frame:
    message_id: int
    flags: int
    sequence: int
    payload: bytes

class Decoder:
    def __init__(self):
        self.buffer = bytearray()

    def feed(self, data):
        self.buffer.extend(data)
        frames = []
        while len(self.buffer) >= 4:
            if self.buffer[:4] != MAGIC:
                pos = self.buffer.find(MAGIC, 1)
                del self.buffer[:pos if pos >= 0 else max(0, len(self.buffer) - 3)]
                if pos < 0:
                    break
            if len(self.buffer) < HEADER.size:
                break
            _, mid, flags, size, seq = HEADER.unpack_from(self.buffer)
            if size > MAX_PAYLOAD:
                del self.buffer[:4]
                continue
            total = HEADER.size + size
            if len(self.buffer) < total:
                break
            frames.append(Frame(mid, flags, seq, bytes(self.buffer[16:total])))
            del self.buffer[:total]
        return frames

def encode(mid, seq, payload=b'', flags=0):
    if len(payload) > MAX_PAYLOAD:
        raise ValueError('payload too large')
    return HEADER.pack(MAGIC, mid, flags, len(payload), seq) + payload

def response_payload(status, body=b''):
    return struct.pack('<HH', status, 0) + body

def parse_response(payload):
    if len(payload) < 4:
        raise ValueError('short response')
    return struct.unpack_from('<HH', payload), payload[4:]

def parse_image(payload):
    if len(payload) < 20:
        raise ValueError('invalid image size')
    session, frame, is_static, width, height = struct.unpack_from('<5I', payload)
    if width <= 0 or height <= 0 or len(payload) != 20 + width * height:
        raise ValueError('invalid image size')
    return (session, frame, is_static, width, height), payload[20:]

def parse_result(payload):
    if len(payload) not in (152, 156):
        raise ValueError('invalid face result size')
    values = struct.unpack_from('<IIIIiiiiffffiffIfIII', payload)
    result = dict(zip(('session','frame','static','has_face','x','y','w','h','face_score',
                       'yaw','pitch','roll','live_status','fake','real','id','score',
                       'matched','recognized','attempt'), values))
    result.update(zip(('track_id','target_active','feature_valid','feature_dim','is_live',
                       'live_score_count','live_mean','det_lost_cnt','face_too_small',
                       'confidence_filtered','head_pose_filtered','eyes_filtered',
                       'live_filterd','eye_vis_right','eye_vis_left','live_last_score',
                       'face_valid_state','face_valid_score'),
                      struct.unpack_from('<i5Ifi5I3fif', payload, 80)))
    result['paper_attack'] = struct.unpack_from('<I', payload, 152)[0] if len(payload) == 156 else 0
    return result

def parse_palm_result(payload):
    if len(payload) not in (48, 60, 72, 84, 96, 212):
        raise ValueError('invalid palm result size')
    values = struct.unpack_from('<IIIiiiifiIII', payload)
    result = dict(zip(('session', 'frame', 'has_palm', 'x', 'y', 'w', 'h',
                     'score', 'id', 'feature_count', 'compare_count', 'reserved'), values))
    if len(payload) == 60:
        result.update(zip(('comparison_valid', 'candidate_id', 'compare_score'),
                          struct.unpack_from('<IIf', payload, 48)))
    elif len(payload) == 72:
        result.update(zip(('comparison_valid', 'candidate_id', 'compare_score',
                           'second_score', 'margin', 'matched'),
                          struct.unpack_from('<II3fI', payload, 48)))
    elif len(payload) in (84, 96, 212):
        result.update(zip(('comparison_valid', 'candidate_id', 'compare_score',
                           'second_score', 'margin', 'matched', 'hand_side',
                           'hand_side_score', 'quality_score'),
                          struct.unpack_from('<II3fII2f', payload, 48)))
    if len(payload) in (96, 212):
        result.update(zip(('area_ratio', 'minimum_area_ratio', 'fully_visible'), struct.unpack_from('<2fI', payload, 84)))
    if len(payload) == 212:
        result.update(zip(('area_ratio', 'minimum_area_ratio', 'fully_visible'), struct.unpack_from('<2fI', payload, 84)))
        point_count, = struct.unpack_from('<I', payload, 96)
        if point_count > 7:
            raise ValueError('invalid palm keypoint count')
        result['keypoints'] = []
        for index in range(point_count):
            x, y, score, visible = struct.unpack_from('<iiff', payload, 100 + index * 16)
            result['keypoints'].append(dict(x=x, y=y, score=score, visible=visible))
    return result

def checked_threshold(value, name='threshold'):
    value = float(value)
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise ValueError(f'{name} must be finite and in [0, 1]')
    return value


@dataclass(frozen=True)
class BusinessPolicy:
    max_frames: int = 60
    fake_frames: int = 8
    window_frames: int = 10
    confirm_frames: int = 2
    pose_degrees: float = 15.0
    live_threshold: float = DEFAULT_FACE_CONFIG[2]
    up_sign: int = 1
    left_sign: int = 1
    palm_samples: int = 12
    timeout_ms: int = 30000
    match_threshold: float = .9
    duplicate_threshold: float = .9
    palm_minimum_score: float = .8

    def encode(self, algorithm, action):
        if algorithm not in (ALGO_FACE, ALGO_PALM) or action not in (1, 2, 3):
            raise ValueError('invalid business algorithm/action')
        if algorithm == ALGO_PALM and self.palm_samples > 16:
            raise ValueError('palm_samples must not exceed 16')
        if not (1 <= self.max_frames <= 10000 and
                1 <= self.fake_frames <= self.window_frames <= 10000 and
                1 <= self.confirm_frames <= self.max_frames and
                1 <= self.palm_samples <= self.max_frames and
                math.isfinite(self.pose_degrees) and 0 < self.pose_degrees < 30 and
                self.up_sign in (-1, 1) and self.left_sign in (-1, 1) and
                1 <= self.timeout_ms <= 600000):
            raise ValueError('invalid business policy')
        for value in (self.live_threshold, self.match_threshold, self.duplicate_threshold,
                      self.palm_minimum_score):
            checked_threshold(value)
        return struct.pack('<6I2f2i2I3f', algorithm, action, self.max_frames, self.fake_frames,
                           self.window_frames, self.confirm_frames, self.pose_degrees,
                           self.live_threshold, self.up_sign, self.left_sign, self.palm_samples,
                           self.timeout_ms, self.match_threshold, self.duplicate_threshold,
                           self.palm_minimum_score)
    def encode_both(self, face_policy=None, palm_policy=None):
        """Encode two recognize policies in face-then-palm wire order."""
        face_policy = face_policy or self
        palm_policy = palm_policy or self
        return (face_policy.encode(ALGO_FACE, 2) +
                palm_policy.encode(ALGO_PALM, 2))




BUSINESS_OUTCOMES = ('idle', 'running', 'commit', 'recognized', 'timeout',
                     'cancelled', 'saved', 'failed')
TEMPLATE_STATUSES = ('ok', 'invalid', 'io', 'full', 'duplicate', 'not_live', 'stale', 'incompatible')


def parse_business(payload):
    if len(payload) not in (60, 72, 80, 104):
        raise ValueError('invalid business event size')
    result = dict(zip(('session', 'request', 'frame', 'algorithm', 'action', 'outcome',
                       'stage', 'frames', 'stage_frames', 'target', 'confirms', 'events',
                       'identity', 'template_status', 'error'), struct.unpack_from('<15I', payload)))
    if len(payload) == 72:
        result.update(zip(('candidate_id', 'compare_score', 'matched'), struct.unpack_from('<IfI', payload, 60)))
    elif len(payload) in (80, 104):
        result.update(zip(('candidate_id', 'compare_score', 'matched', 'second_score', 'margin'),
                          struct.unpack_from('<IfIff', payload, 60)))
    if len(payload) == 104:
        result.update(zip(('hand_side', 'hand_side_score', 'quality_score', 'best_quality', 'valid_samples', 'palm_reason'),
                          struct.unpack_from('<I3f2I', payload, 80)))
    if result['outcome'] >= len(BUSINESS_OUTCOMES):
        raise ValueError('invalid business outcome')
    result['outcome_name'] = BUSINESS_OUTCOMES[result['outcome']]
    return result

CAP_PALM_DETAILS = 1 << 7
PALM_DETAILS = 0x147
PALM_REGISTRY_DETAILS = 0x148
PALM_HAND_NAMES = {0: '未知（旧模板需重新注册）', 1: '左手', 2: '右手'}
PALM_REASONS = ('请保持掌心稳定', '请将掌心放入检测框', '样本质量不足',
                '手别不确定，请调整角度', '左右手变化，重新采样', '无有效特征',
                '固件不支持手别判断', '相似度不足', 'Top1/Top2 间隔不足', '请调整距离，让手掌完整进入画面')

GET_PALM_AREA = 0x149
SET_PALM_AREA = 0x14a

_PALM_COMMANDS = frozenset((PALM_START, PALM_STOP, GET_PALM_CONFIG, SET_PALM_CONFIG,
                            PALM_DETAILS, PALM_REGISTRY_DETAILS, GET_PALM_AREA, SET_PALM_AREA))


def encode_image_chunks(width, height, pixels, chunk_size=IMAGE_CHUNK_MAX_DATA):
    total = width * height
    if (type(width) is not int or type(height) is not int or width <= 0 or height <= 0 or
            len(pixels) != total or type(chunk_size) is not int or
            not 1 <= chunk_size <= 4096 - IMAGE_CHUNK_HEADER.size):
        raise ValueError('invalid image chunk upload arguments')
    return tuple(
        IMAGE_CHUNK_HEADER.pack(width, height, offset, total) + pixels[offset:offset + chunk_size]
        for offset in range(0, total, chunk_size))


def requires_palm(message_id, payload=b''):
    """Include shared business/registry commands that select Palm or both engines."""
    return (message_id in _PALM_COMMANDS or message_id == CMD_BIO_BEGIN_BOTH or
            (message_id in (BIO_BEGIN, BIO_REGISTRY, BIO_DELETE) and len(payload) >= 4 and
             bool(struct.unpack_from('<I', payload)[0] & ALGO_PALM)))


def face_scene_subscription(capabilities, mask):
    """Face scene and generic face/palm tuning share the diagnostic subscription."""
    return mask | SUB_FACE_SCENE if capabilities & (CAP_FACE_SCENE | CAP_IMAGE_TUNING) and mask & 2 else mask


def parse_face_scene(payload):
    if len(payload) != FACE_SCENE_PAYLOAD.size:
        raise ValueError('invalid face scene size')
    return dict(zip(('session', 'frame', 'flags', 'face_mean_x100',
                     'background_mean_x100', 'background_gap_x100',
                     'left_mean_x100', 'right_mean_x100', 'side_delta_x100',
                     'side_ratio_x1000', 'side_bright_x100',
                     'face_highlights_x10000', 'face_shadows_x10000', 'analyze_us'),
                    FACE_SCENE_PAYLOAD.unpack(payload)))


def scene_label(scene):
    if scene is None or not scene['flags'] & SCENE_VALID:
        return '—'
    labels = [label for bit, label in ((2, '逆光'), (4, '侧光'), (8, '偏暗'), (16, '过曝'))
              if scene['flags'] & bit]
    return ' / '.join(labels) if labels else '正常'


def parse_image_tuning(payload):
    if len(payload) not in (IMAGE_TUNING_PAYLOAD.size,
                             IMAGE_TUNING_PAYLOAD.size + IMAGE_TUNING_BRIGHTNESS.size):
        raise ValueError('invalid image tuning size')
    result = dict(zip(('session', 'frame', 'valid', 'source', 'assessment', 'advice',
                     'mean_x100', 'target_min_x100', 'target_max_x100', 'analyze_us',
                     'mode', 'level', 'preference', 'state', 'profile_version',
                     'switches', 'failures', 'scene_flags'), IMAGE_TUNING_PAYLOAD.unpack_from(payload)))
    result.update(highlights_x10000=None, shadows_x10000=None)
    if len(payload) > IMAGE_TUNING_PAYLOAD.size:
        result['highlights_x10000'], result['shadows_x10000'] = IMAGE_TUNING_BRIGHTNESS.unpack_from(
            payload, IMAGE_TUNING_PAYLOAD.size)
    return result


def tuning_label(result):
    if result is None:
        return '等待光照采样'
    source = {0: '无目标·全图', 1: '人脸', 2: '手掌', 3: '目标区域'}.get(result['source'], '未知来源')
    if not result['valid']:
        return f'{source} · 无法判断'
    assessment = {1: '偏暗', 2: '合适', 3: '偏亮'}.get(result['assessment'], '无法判断')
    advice = {1: '建议提亮', 2: '建议保持', 3: '建议调暗'}.get(result['advice'], '暂无建议')
    return f"{source} · {assessment} · {advice} · 均值 {result['mean_x100']/100:.1f}"


def tuning_mode_label(result):
    if result is None:
        return '等待设备状态'
    mode = result['mode']
    if mode == 0:
        return '观察模式 · 仅判断，不写寄存器'
    if mode == 2:
        return '手动接管 · 光照判断继续，自动写寄存器已暂停；重启识别会话恢复'
    if mode == 3:
        return '调参故障 · 自动写寄存器已暂停'
    if mode == 1:
        suffix = ' · 已达边界' if result.get('state') == 4 else ''
        return f"自动调参 · 当前档位 {result['level']:+d} · 累计应用 {result['switches']} 次{suffix}"
    return '未知调参状态'


GET_METERING_STATE = 0x0139
READ_METERING_STATE = 0x013A
METERING_STATE = 0x0209
CAP_METERING_STATE = 1 << 14
SUB_METERING_STATE = 1 << 3
METERING_PAYLOAD = struct.Struct('<8Ii3I8B')
METERING_SOURCES = ('默认恢复', '人脸跟随', '手掌跟随', '无目标', '手动', '来源未知')

def parse_metering_state(payload):
    if len(payload) != METERING_PAYLOAD.size:
        raise ValueError('invalid metering state size')
    v = METERING_PAYLOAD.unpack(payload)
    result = dict(zip(('revision', 'values_revision', 'session', 'frame', 'updated_ms',
                      'flags', 'source', 'known_mask', 'error', 'read_us', 'width', 'height'), v[:12]))
    if result['flags'] & ~7 or result['known_mask'] > 255 or result['source'] >= len(METERING_SOURCES):
        raise ValueError('invalid metering state fields')
    if (result['width'], result['height']) != (640, 480):
        raise ValueError('unsupported metering coordinate space')
    result['values'] = v[12:]
    return result

def metering_rectangles(state, width, height):
    """Big bounds and a concentric small window, scaled to preview pixels.

    P1:0c/0d encode small-window width/height in four-pixel units.
    """
    if not state or not state['flags'] & 1 or state['known_mask'] != 255 or state['error']:
        return ()
    x0,y0,x1,y1 = state['values'][:4]
    x0,x1,y0,y1 = x0*4,x1*4,y0*2,y1*2
    if x1 <= x0 or y1 <= y0:
        return ()
    sx,sy = width/state['width'],height/state['height']
    rects = [(x0,y0,x1-x0,y1-y0)]
    small_w,small_h = state['values'][6]*4,state['values'][7]*4
    if small_w > 0 and small_h > 0:
        cx,cy = (x0+x1)/2,(y0+y1)/2
        rects.append((cx-small_w/2,cy-small_h/2,small_w,small_h))
    return tuple((x*sx,y*sy,w*sx,h*sy) for x,y,w,h in rects)

def newer_revision(new, old):
    return 0 < ((new-old) & 0xffffffff) < 0x80000000


def encode_image_tuning_config(face_min, face_max, palm_min, palm_max):
    return struct.pack("<4I", face_min, face_max, palm_min, palm_max)

def decode_image_tuning_config(data):
    if len(data) != 16:
        raise ValueError("image tuning config response must be 16 bytes")
    return struct.unpack("<4I", data)
