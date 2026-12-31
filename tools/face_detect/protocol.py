"""CUP2 2.2 wire codec. See the app's docs/protocol.md."""
from dataclasses import dataclass
import math
import struct

HEADER = struct.Struct('<4sHHII')
MAX_PAYLOAD = 320 * 1024
VERSION = 0x00020002
CAP_HOST_FLOW = 4
NEXT_FRAME, COMMIT_REGISTER, END = 0x118, 0x119, 0x11a
HELLO, STATUS, SUBSCRIBE = 0x100, 0x101, 0x102
CAMERA_START, CAMERA_STOP, CAMERA_STATUS = 0x106, 0x107, 0x108
CAMERA_STATE, PREVIEW_IMAGE = 0x205, 0x206
CAP_SEPARATE_CAMERA = 2
START, STOP, IR = 0x104, 0x105, 0x109
REGISTER, REGISTRY, DELETE = 0x110, 0x111, 0x112
REGISTER_IMAGE, CANCEL = 0x116, 0x117
GET_CONFIG, SET_CONFIG, DEFAULT_CONFIG = 0x120, 0x121, 0x122
RESULT, IMAGE, REGISTRATION, STATE = 0x200, 0x202, 0x203, 0x204
CONFIG = struct.Struct('<IIffffIfff')
DEFAULTS = (5, 5, .8, .7, 30., .2, 50, .5, .9, .5)
CONFIG_NAMES = ('活体滑窗长度', '最少活体样本数', '单帧活体阈值', '正样本占比',
                '头姿上限', '关键点置信度', '人脸框下限', '人眼可见度', '去重／识别相似度',
                '人脸有效性阈值')
ERRORS = ('成功', '参数错误', '不支持', '忙碌', '状态错误', '存储或设备错误', '容量不足',
          '超时', '算法错误', '重复人脸', '活体未通过', '已取消', '协议版本不匹配，请配套升级 CUP2 2.2 固件与 GUI')

@dataclass(frozen=True)
class Frame:
    message_id: int
    flags: int
    sequence: int
    payload: bytes

class Decoder:
    def __init__(self): self.buffer = bytearray()
    def feed(self, data):
        self.buffer.extend(data)
        frames = []
        while len(self.buffer) >= 4:
            if self.buffer[:4] != b'CUP2':
                pos = self.buffer.find(b'CUP2', 1)
                del self.buffer[:pos if pos >= 0 else max(0, len(self.buffer)-3)]
                if pos < 0: break
            if len(self.buffer) < HEADER.size: break
            _, mid, flags, size, seq = HEADER.unpack_from(self.buffer)
            if size > MAX_PAYLOAD:
                del self.buffer[:4]
                continue
            if len(self.buffer) < HEADER.size + size: break
            frames.append(Frame(mid, flags, seq, bytes(self.buffer[16:16+size])))
            del self.buffer[:16+size]
        return frames

def encode(mid, seq, payload=b'', flags=0):
    if len(payload) > MAX_PAYLOAD: raise ValueError('payload too large')
    return HEADER.pack(b'CUP2', mid, flags, len(payload), seq) + payload

def checked_config(values, height=240):
    if len(values) != 10: raise ValueError('需要十个参数')
    w, n, live, vote, pose, landmark, size, eye, score, detect = values
    if any(not math.isfinite(v) for v in values): raise ValueError('参数必须是有限数值')
    if any(int(values[i]) != values[i] for i in (0, 1, 6)): raise ValueError('样本数和像素必须为整数')
    if not (1 <= n <= w <= 16 and 0 < pose <= 180 and 1 <= size <= height): raise ValueError('参数范围错误')
    if any(not 0 <= v <= 1 for v in (live, vote, landmark, eye, score, detect)): raise ValueError('阈值范围为 0..1')
    return CONFIG.pack(int(w), int(n), live, vote, pose, landmark, int(size), eye, score, detect)

def parse_result(payload):
    if len(payload) != 152: raise ValueError('需要 CUP2 2.2 结果，请更新固件和 GUI')
    v = struct.unpack_from('<IIIIiiiiffffiffIfIII', payload)
    result = dict(zip(('session','frame','static','has_face','x','y','w','h','face_score',
                     'yaw','pitch','roll','live_status','fake','real','id','score','matched','recognized','attempt'), v))
    result.update(zip(('track_id','target_active','feature_valid','feature_dim','is_live','live_score_count',
                       'live_mean','det_lost_cnt','face_too_small','confidence_filtered','head_pose_filtered',
                       'eyes_filtered','live_filterd','eye_vis_right','eye_vis_left','live_last_score',
                       'face_valid_state','face_valid_score'), struct.unpack_from('<i5Ifi5I3fif', payload, 80)))
    return result

def parse_image(payload):
    if len(payload) < 20: raise ValueError('invalid image size')
    session, frame, static, w, h = struct.unpack_from('<5I', payload)
    if w <= 0 or h <= 0: raise ValueError('invalid image dimensions')
    if len(payload) != 20+w*h: raise ValueError('invalid image size')
    return (session,frame,static), payload[20:]
