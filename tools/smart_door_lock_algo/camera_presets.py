"""Offline GC0328 camera tuning presets.

The preset format deliberately contains model semantics instead of device
capability data.  This keeps editing useful while no camera is connected and
gives the GUI one place to validate values before sending them to a device.
"""
from dataclasses import dataclass, asdict
import json
import os
import tempfile
from pathlib import Path

PRESET_VERSION = 1
MODEL_GC0328 = 'GC0328'
FPS_OPTIONS = (24, 20, 15, 12, 10, 8, 6)


def exposure_limit(fps):
    return min(4095, (11520 + fps // 2) // fps)


def scale_exposure(value, old_fps, new_fps):
    return min(exposure_limit(new_fps), (value * old_fps + new_fps // 2) // new_fps)


@dataclass
class CameraPreset:
    name: str
    brightness_d5: int = 0x00
    target_y: int = 0x80
    max_post_gain: int = 0xC0
    max_pre_gain: int = 0x60
    exposure_lines: int = 480
    fps: int = 24
    model: str = MODEL_GC0328
    contrast_d3: int = 0x40
    contrast_center_d4: int = 0x80

    def validate(self):
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError('预设名称不能为空')
        if self.model != MODEL_GC0328:
            raise ValueError(f'暂不支持摄像头型号：{self.model}')
        for field in ('brightness_d5', 'contrast_d3', 'contrast_center_d4',
                      'target_y', 'max_post_gain', 'max_pre_gain'):
            value = getattr(self, field)
            if type(value) is not int or not 0 <= value <= 0xff:
                raise ValueError(f'{field} 必须在 0x00..0xFF 范围内')
        if type(self.fps) is not int or not 1 <= self.fps <= 120:
            raise ValueError('帧率必须为 1..120 fps 的整数；可用档位由设备声明')
        if type(self.exposure_lines) is not int or not 0 <= self.exposure_lines <= exposure_limit(self.fps):
            raise ValueError(f'曝光时间必须在 0..{exposure_limit(self.fps)} 行时间单位内')
        return self

    def to_dict(self):
        self.validate()
        return asdict(self)

    @classmethod
    def from_dict(cls, value):
        if not isinstance(value, dict):
            raise ValueError('预设必须是对象')
        allowed = {
            'name', 'brightness_d5', 'target_y', 'max_post_gain',
            'max_pre_gain', 'exposure_lines', 'fps',
            'dynamic_measure_window', 'model',
            'contrast_d3', 'contrast_center_d4',
        }
        unknown = set(value) - allowed
        if unknown:
            raise ValueError(f'预设包含未知字段：{sorted(unknown)}')
        # Accept the legacy switch on import without applying/exporting it.
        value = dict(value)
        if 'dynamic_measure_window' in value:
            if type(value.pop('dynamic_measure_window')) is not bool:
                raise ValueError('动态测光窗口开关必须为布尔值')
        preset = cls(**value)
        return preset.validate()

    def register_operations(self):
        """Return the ordered raw writes used by the GUI preview/apply flow."""
        self.validate()
        return [
            (0, 0xD3, self.contrast_d3),
            (0, 0xD4, self.contrast_center_d4),
            (0, 0xD5, self.brightness_d5),
            (1, 0x13, self.target_y),
            (1, 0x21, self.max_post_gain),
            (1, 0x22, self.max_pre_gain),
        ]


def default_preset():
    return CameraPreset('GC0328 默认')


def _read_register(client, page, reg):
    from . import protocol as p

    request = p.encode_camera_register_request(0, p.REG_TIMING_IMMEDIATE, 0x21, page, reg)
    reply = p.parse_camera_register_response(client.command(p.CAMERA_REG_READ, request))
    if reply[:5] != (0, p.REG_TIMING_IMMEDIATE, 0x21, page, reg) or not 0 <= reply[5] <= 255:
        raise ValueError(f'寄存器响应不匹配 P{page}:0x{reg:02X}')
    return reply[5]


def _read_exposure_levels(client):
    """Return all four P1 exposure levels, or None for a torn word."""
    levels = []
    for reg in range(0x2b, 0x33, 2):
        high = _read_register(client, 1, reg) & 0x0f
        low = _read_register(client, 1, reg + 1)
        if high != (_read_register(client, 1, reg) & 0x0f):
            return None
        levels.append((high << 8) | low)
    return levels


def read_configured_exposure(client):
    """Read the common configured exposure; never substitute P0 actual exposure."""
    for _ in range(3):
        levels = _read_exposure_levels(client)
        if levels is not None and len(set(levels)) == 1:
            return levels[0]
    raise ValueError('P1:0x2B～0x32 曝光配置不一致或读取期间变化，请重试')


def read_actual_exposure(client):
    """Read P0 exposure in line units, retrying if the high nibble changes."""
    for _ in range(3):
        high = _read_register(client, 0, 0x03) & 0x0f
        low = _read_register(client, 0, 0x04)
        if high == (_read_register(client, 0, 0x03) & 0x0f):
            return (high << 8) | low
    raise ValueError('P0:0x03、P0:0x04 实际曝光在读取期间变化，请重试')


def read_device_values(client):
    """Read a consistent preset without writing or changing automatic control."""
    from . import protocol as p

    for _ in range(3):
        fps = p.decode_camera_fps(client.command(p.GET_CAMERA_FPS))
        values = {key: _read_register(client, page, reg) for key, page, reg in (
            ('contrast_d3', 0, 0xd3), ('contrast_center_d4', 0, 0xd4),
            ('brightness_d5', 0, 0xd5), ('target_y', 1, 0x13),
            ('max_post_gain', 1, 0x21), ('max_pre_gain', 1, 0x22))}
        levels = _read_exposure_levels(client)
        fps_after = p.decode_camera_fps(client.command(p.GET_CAMERA_FPS))
        if fps == fps_after and levels is not None and len(set(levels)) == 1:
            values.update(exposure_lines=levels[0], fps=fps)
            return values
    raise ValueError('帧率或 P1:0x2B～0x32 曝光配置在读取期间变化或不一致，请重试')


class PresetStore:
    """Small JSON store used by the desktop GUI."""

    def __init__(self, path):
        self.path = Path(path)

    def load(self):
        if not self.path.exists():
            return [default_preset()]
        document = json.loads(self.path.read_text(encoding='utf-8'))
        if not isinstance(document, dict) or document.get('version') != PRESET_VERSION:
            raise ValueError('不支持的摄像头预设文件版本')
        values = document.get('presets')
        if not isinstance(values, list) or not values:
            raise ValueError('预设文件必须包含非空 presets 列表')
        return [CameraPreset.from_dict(value) for value in values]

    def save(self, presets):
        values = list(presets)
        if not values:
            raise ValueError('至少需要保留一组摄像头预设')
        document = {
            'version': PRESET_VERSION,
            'model': MODEL_GC0328,
            'presets': [CameraPreset.from_dict(p.to_dict()).to_dict()
                        if isinstance(p, CameraPreset) else CameraPreset.from_dict(p).to_dict()
                        for p in values],
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                    dir=self.path.parent, prefix=self.path.name + '.', suffix='.tmp',
                    delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(json.dumps(document, ensure_ascii=False, indent=2) + '\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()

