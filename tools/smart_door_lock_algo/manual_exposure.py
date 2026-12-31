"""Session-scoped manual exposure over the existing CUP2 camera commands."""
from dataclasses import dataclass, replace

from . import protocol as p
from .camera_presets import read_configured_exposure, scale_exposure


@dataclass(frozen=True)
class ExposureState:
    fps: int
    max_lines: int
    configured_lines: int
    actual_lines: int
    fixed_lines: int
    global_gain: int
    pre_gain: int
    post_gain: int
    target_y: int
    max_post_gain: int
    max_pre_gain: int
    aec_enabled: bool
    tuning_enabled: bool


class ManualExposureSession:
    def __init__(self, client):
        self.client = client
        self.active = False
        self.uncertain = False
        self._prior_aec = None
        self._prior_fixed_lines = None
        self._prior_tuning = None
        self._prior_gains = None
        self._changed_gains = set()
        self._last_state = None

    def _read_register(self, page, register):
        request = p.encode_camera_register_request(0, p.REG_TIMING_IMMEDIATE, 0x21,
                                                   page, register)
        reply = p.parse_camera_register_response(
            self.client.command(p.CAMERA_REG_READ, request))
        if reply[:5] != (0, p.REG_TIMING_IMMEDIATE, 0x21, page, register) or reply[5] > 0xff:
            raise ValueError(f'寄存器响应不匹配 P{page}:0x{register:02X}')
        return reply[5]

    def _set_aec(self, enabled, lines=0):
        mode = p.EXPOSURE_AUTO if enabled else p.EXPOSURE_FIXED
        error = None
        try:
            reply = self.client.command(p.SET_EXPOSURE_MODE,
                                        p.encode_exposure_mode(mode, lines))
            actual = p.parse_exposure_mode(reply)
        except Exception as exc:
            error = exc
            try:
                actual = p.parse_exposure_mode(self.client.command(p.GET_EXPOSURE_MODE))
            except Exception:
                raise error
        if actual['mode'] != mode or (lines and actual['fixed_lines'] != lines):
            if error is not None:
                raise error
            raise OSError('AEC 模式或固定曝光回读不匹配')
        return actual

    def _state_from_mode(self, before, mode):
        state = replace(before, fps=mode['fps'], max_lines=mode['max_lines'],
                        actual_lines=mode['actual_lines'], fixed_lines=mode['fixed_lines'],
                        aec_enabled=mode['mode'] == p.EXPOSURE_AUTO)
        self._last_state = state
        return state

    def _write_register(self, page, register, target):
        request = p.encode_camera_register_request(0, p.REG_TIMING_IMMEDIATE, 0x21,
                                                   page, register, target)
        error = None
        try:
            reply = p.parse_camera_register_response(
                self.client.command(p.CAMERA_REG_WRITE, request))
            if reply != (0, p.REG_TIMING_IMMEDIATE, 0x21, page, register, target):
                error = ValueError(f'寄存器写入响应不匹配 P{page}:0x{register:02X}')
        except Exception as exc:
            error = exc
        try:
            actual = self._read_register(page, register)
        except Exception:
            if error is not None:
                raise error
            raise
        if actual != target:
            if error is not None:
                raise error
            raise OSError(f'寄存器回读不匹配 P{page}:0x{register:02X}')

    def _restore_gains(self):
        if not self._changed_gains:
            return
        try:
            for register in sorted(self._changed_gains):
                self._write_register(0, register, self._prior_gains[register])
        except Exception:
            self.uncertain = True
            raise
        self._changed_gains.clear()
        if self._last_state is not None:
            self._last_state = replace(self._last_state,
                                       global_gain=self._prior_gains[0x70],
                                       pre_gain=self._prior_gains[0x71],
                                       post_gain=self._prior_gains[0x72])

    def _set_tuning(self, enabled):
        current = p.decode_image_tuning_enabled(self.client.command(p.GET_IMAGE_TUNING))
        if current == enabled:
            return
        error = None
        try:
            self.client.command(p.SET_IMAGE_TUNING, p.encode_image_tuning_enabled(enabled))
        except Exception as exc:
            error = exc
        try:
            actual = p.decode_image_tuning_enabled(self.client.command(p.GET_IMAGE_TUNING))
        except Exception:
            if error is not None:
                raise error
            raise
        if actual != enabled:
            if error is not None:
                raise error
            raise OSError('场景自动调节状态回读不匹配')

    def read(self):
        tuning = p.decode_image_tuning_enabled(self.client.command(p.GET_IMAGE_TUNING))
        mode = p.parse_exposure_mode(self.client.command(p.GET_EXPOSURE_MODE))
        controls = p.parse_camera_controls(self.client.command(p.GET_CAMERA_CONTROLS))
        exposure = next((item for item in controls if item.control_id == p.CAMERA_EXPOSURE), None)
        if exposure is None or not exposure.supported or not exposure.runtime_writable:
            raise RuntimeError('固件不支持运行时曝光控制')
        state = ExposureState(fps=mode['fps'], max_lines=mode['max_lines'],
                              configured_lines=read_configured_exposure(self.client),
                              actual_lines=mode['actual_lines'], fixed_lines=mode['fixed_lines'],
                              global_gain=self._read_register(0, 0x70),
                              pre_gain=self._read_register(0, 0x71),
                              post_gain=self._read_register(0, 0x72),
                              target_y=self._read_register(1, 0x13),
                              max_post_gain=self._read_register(1, 0x21),
                              max_pre_gain=self._read_register(1, 0x22),
                              aec_enabled=mode['mode'] == p.EXPOSURE_AUTO,
                              tuning_enabled=tuning)
        self._last_state = state
        return state

    def begin(self):
        if self.active or self.uncertain:
            raise RuntimeError('手动曝光会话已经开启或设备状态未确认')
        before = self.read()
        if not before.aec_enabled and before.tuning_enabled:
            raise RuntimeError('AEC 已关闭但五档自动调节仍开启，请先确认设备状态')
        self._prior_tuning = before.tuning_enabled
        self._prior_aec = before.aec_enabled
        self._prior_fixed_lines = before.fixed_lines or before.actual_lines
        self._prior_gains = {0x70: before.global_gain,
                             0x71: before.pre_gain, 0x72: before.post_gain}
        self._changed_gains.clear()
        try:
            self._set_tuning(False)
            self._set_aec(False)
            state = self.read()
            if state.tuning_enabled or state.aec_enabled:
                raise OSError('手动曝光状态回读不匹配')
        except Exception:
            try:
                self._set_aec(self._prior_aec,
                              0 if self._prior_aec else self._prior_fixed_lines)
                self._set_tuning(self._prior_tuning)
            except Exception:
                self.uncertain = True
            raise
        self.active = True
        return state

    def set_register(self, register, value):
        fields = {0x13: 'target_y', 0x21: 'max_post_gain', 0x22: 'max_pre_gain'}
        if register not in fields or type(value) is not int or not 0 <= value <= 0xff:
            raise ValueError('仅支持 P1:13/21/22 的 0x00..0xFF 原始值')
        if not self.active or self.uncertain:
            raise RuntimeError('手动曝光未开启或设备状态未确认')
        state = self._last_state or self.read()
        if state.tuning_enabled:
            self.uncertain = True
            raise RuntimeError('设备已退出手动调参状态，请重新读取')
        if not state.aec_enabled:
            raise RuntimeError('固定曝光模式下目标亮度和 AEC 增益上限不可调')
        old = getattr(state, fields[register])
        if value == old:
            return state
        try:
            self._write_register(1, register, value)
        except Exception:
            try:
                self._write_register(1, register, old)
            except Exception:
                self.uncertain = True
            raise
        result = replace(state, **{fields[register]: value})
        self._last_state = result
        return result

    def set_gain(self, register, value):
        fields = {0x70: 'global_gain', 0x71: 'pre_gain', 0x72: 'post_gain'}
        if register not in fields or type(value) is not int or not 0 <= value <= 0xff:
            raise ValueError('仅支持 P0:70/71/72 的 0x00..0xFF 原始值')
        if not self.active or self.uncertain:
            raise RuntimeError('手动调参未开启或设备状态未确认')
        state = self._last_state or self.read()
        if state.tuning_enabled:
            self.uncertain = True
            raise RuntimeError('场景自动调节已重新开启，请重新读取')
        if state.aec_enabled:
            raise RuntimeError('请先关闭 AEC，再调整传感器增益')
        old = getattr(state, fields[register])
        if value == old:
            return state
        try:
            self._write_register(0, register, value)
        except Exception:
            try:
                self._write_register(0, register, old)
            except Exception:
                self.uncertain = True
            raise
        result = replace(state, **{fields[register]: value})
        self._changed_gains.add(register)
        self._last_state = result
        return result

    def set_aec(self, enabled):
        if type(enabled) is not bool:
            raise ValueError('AEC 开关必须是布尔值')
        if not self.active or self.uncertain:
            raise RuntimeError('手动曝光未开启或设备状态未确认')
        before = self._last_state or self.read()
        if before.tuning_enabled:
            self.uncertain = True
            raise RuntimeError('场景自动调节已重新开启，请重新读取')
        if before.aec_enabled == enabled:
            return before
        try:
            if enabled:
                self._restore_gains()
            self._set_aec(enabled)
        except Exception:
            try:
                current = self.read()
                if current.aec_enabled != before.aec_enabled:
                    self._set_aec(before.aec_enabled,
                                  0 if before.aec_enabled else before.fixed_lines)
            except Exception:
                self.uncertain = True
            raise
        return self.read()

    def set_fps(self, fps):
        if not self.active or self.uncertain:
            raise RuntimeError('手动曝光未开启或设备状态未确认')
        if type(fps) is not int or not 1 <= fps <= 30:
            raise ValueError('帧率必须是 1..30 的整数')
        state = self._last_state or self.read()
        if state.tuning_enabled:
            self.uncertain = True
            raise RuntimeError('设备已退出手动调参状态，请重新读取')
        if fps == state.fps:
            return state
        expected_fixed = (scale_exposure(state.fixed_lines, state.fps, fps)
                          if not state.aec_enabled else 0)
        error = None
        try:
            self.client.command(p.SET_CAMERA_FPS, p.encode_camera_fps(fps))
        except Exception as exc:
            error = exc
        try:
            applied = self.read()
        except Exception:
            self.uncertain = True
            if error is not None:
                raise error
            raise
        if (applied.fps != fps or applied.aec_enabled != state.aec_enabled or
                (not state.aec_enabled and
                 (applied.fixed_lines != expected_fixed or
                  applied.actual_lines != expected_fixed))):
            try:
                self.client.command(p.SET_CAMERA_FPS, p.encode_camera_fps(state.fps))
                restored = self.read()
                if (restored.fps != state.fps or
                        (not state.aec_enabled and restored.fixed_lines != state.fixed_lines)):
                    self.uncertain = True
            except Exception:
                self.uncertain = True
            if error is not None:
                raise error
            raise OSError('帧率或固定曝光回读不匹配')
        return applied

    def set_lines(self, lines):
        if not self.active or self.uncertain:
            raise RuntimeError('手动曝光未开启或设备状态未确认')
        state = self._last_state or self.read()
        if state.tuning_enabled:
            self.uncertain = True
            raise RuntimeError('设备已退出手动调参状态，请重新读取')
        if type(lines) is not int or not 1 <= lines <= state.max_lines:
            raise ValueError(f'曝光行数必须在 1..{state.max_lines} 之间')
        if not state.aec_enabled:
            if lines == state.fixed_lines:
                return state
            try:
                mode = self._set_aec(False, lines)
            except Exception:
                try:
                    current = self.read()
                    if current.fixed_lines != state.fixed_lines:
                        self._set_aec(False, state.fixed_lines)
                except Exception:
                    self.uncertain = True
                raise
            return self._state_from_mode(state, mode)
        if lines == state.configured_lines:
            return state
        previous = [(reg, self._read_register(1, reg)) for reg in range(0x2b, 0x33)]
        error = None
        try:
            self.client.command(p.SET_CAMERA_CONTROL,
                                p.encode_camera_control(p.CAMERA_EXPOSURE, lines))
        except Exception as exc:
            error = exc
        try:
            applied = read_configured_exposure(self.client)
        except Exception as exc:
            applied = None
            if error is None:
                error = exc
        if applied != lines:
            try:
                for reg, value in previous:
                    self._write_register(1, reg, value)
                if read_configured_exposure(self.client) != state.configured_lines:
                    raise OSError('曝光配置恢复回读不匹配')
            except Exception:
                self.uncertain = True
            if error is not None:
                raise error
            raise OSError('曝光配置回读不匹配')
        result = replace(state, configured_lines=lines)
        self._last_state = result
        return result

    def end(self):
        if not self.active or self._prior_aec is None or self._prior_tuning is None:
            raise RuntimeError('没有可恢复的手动曝光会话')
        try:
            if self._changed_gains:
                current = self._last_state or self.read()
                if current.aec_enabled:
                    self._set_aec(False)
                self._restore_gains()
            self._set_aec(self._prior_aec,
                          0 if self._prior_aec else self._prior_fixed_lines)
            self._set_tuning(self._prior_tuning)
            state = self.read()
            if state.aec_enabled != self._prior_aec or state.tuning_enabled != self._prior_tuning:
                raise OSError('自动曝光状态回读不匹配')
        except Exception:
            self.uncertain = True
            raise
        self.active = False
        self.uncertain = False
        self._prior_aec = self._prior_fixed_lines = self._prior_tuning = None
        self._prior_gains = None
        self._changed_gains.clear()
        return state
