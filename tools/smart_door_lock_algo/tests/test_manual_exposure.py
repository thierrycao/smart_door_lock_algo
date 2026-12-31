"""Manual-exposure transactions against the existing CUP2 camera protocol."""
import struct
import unittest

from tools.smart_door_lock_algo import protocol as p

try:
    from tools.smart_door_lock_algo.manual_exposure import ManualExposureSession
except ModuleNotFoundError:
    ManualExposureSession = None


class CameraDevice:
    def __init__(self, *, tuning=True, aec=0xa5):
        self.tuning = tuning
        self.registers = {(0, 0x4f): aec, (0, 0x03): 0, (0, 0x04): 240,
                          (0, 0x70): 0x45, (0, 0x71): 0x60, (0, 0x72): 0xc0,
                          (1, 0x13): 0x80, (1, 0x21): 0xc0, (1, 0x22): 0x60}
        self.fps = 24
        self.lines = 240
        self.commands = []
        self.fail_aec_write = False
        self.lose_aec_ack = False
        self.partial_exposure_write = False
        self.fixed_lines = 0
        self._write_exposure(self.lines)

    def _write_exposure(self, lines):
        self.lines = lines
        for high in range(0x2b, 0x33, 2):
            self.registers[1, high] = (lines >> 8) & 0x0f
            self.registers[1, high + 1] = lines & 0xff
        self.registers[0, 0x03] = (lines >> 8) & 0x0f
        self.registers[0, 0x04] = lines & 0xff

    def _exposure_payload(self):
        actual = ((self.registers[0, 0x03] & 0x0f) << 8) | self.registers[0, 0x04]
        maximum = min(4095, (11520 + self.fps // 2) // self.fps)
        fixed = not bool(self.registers[0, 0x4f] & 1)
        return struct.pack('<5I', int(fixed),
                           (self.fixed_lines or actual) if fixed else 0,
                           actual, maximum, self.fps)

    def command(self, mid, payload=b'', **_kwargs):
        self.commands.append((mid, payload))
        if mid == p.GET_IMAGE_TUNING:
            return p.encode_image_tuning_enabled(self.tuning)
        if mid == p.SET_IMAGE_TUNING:
            self.tuning = p.decode_image_tuning_enabled(payload)
            return b''
        if mid == p.GET_CAMERA_FPS:
            return struct.pack('<I', self.fps)
        if mid == p.GET_EXPOSURE_MODE:
            return self._exposure_payload()
        if mid == p.SET_EXPOSURE_MODE:
            mode, lines = p.EXPOSURE_MODE_REQUEST.unpack(payload)
            old = self.registers[0, 0x4f]
            target = old & ~1 if mode == p.EXPOSURE_FIXED else old | 1
            if old != target and self.fail_aec_write:
                raise OSError('sensor NACK')
            self.registers[0, 0x4f] = target
            if mode == p.EXPOSURE_FIXED:
                if lines == 0:
                    lines = ((self.registers[0, 0x03] & 0x0f) << 8) | self.registers[0, 0x04]
                self.registers[0, 0x03] = (self.registers[0, 0x03] & 0xf0) | (lines >> 8)
                self.registers[0, 0x04] = lines & 0xff
                self.fixed_lines = lines
            else:
                self.fixed_lines = 0
            if self.lose_aec_ack:
                self.lose_aec_ack = False
                raise TimeoutError('write applied, ACK lost')
            return self._exposure_payload()
        if mid == p.SET_CAMERA_FPS:
            fps, = struct.unpack('<I', payload)
            if fps not in (24, 20, 15, 12, 10, 8, 6):
                raise ValueError('unsupported fps')
            old_fps = self.fps
            maximum = min(4095, (11520 + fps // 2) // fps)
            exposure = min(maximum, (self.lines * old_fps + fps // 2) // fps)
            fixed = min(maximum, (self.fixed_lines * old_fps + fps // 2) // fps) if self.fixed_lines else 0
            self.fps = fps
            if self.fixed_lines:
                self.lines = exposure
                self.fixed_lines = fixed
                self.registers[0, 0x03] = (self.registers[0, 0x03] & 0xf0) | (fixed >> 8)
                self.registers[0, 0x04] = fixed & 0xff
                for high in range(0x2b, 0x33, 2):
                    self.registers[1, high] = (exposure >> 8) & 0x0f
                    self.registers[1, high + 1] = exposure & 0xff
            else:
                self._write_exposure(exposure)
            return b''
        if mid == p.GET_CAMERA_CONTROLS:
            maximum = min(4095, (11520 + self.fps // 2) // self.fps)
            return p.CAMERA_CONTROL_DESC.pack(p.CAMERA_EXPOSURE, 3, 0, maximum, 1,
                                              maximum, self.lines)
        if mid in (p.CAMERA_REG_READ, p.CAMERA_REG_WRITE):
            fmt, timing, addr, page, reg, value = p.CAMERA_REG_REQUEST.unpack(payload)
            if (fmt, timing, addr) != (0, 0, 0x21):
                raise ValueError('unexpected camera address')
            returned = self.registers[page, reg]
            if mid == p.CAMERA_REG_WRITE:
                if (page, reg) == (0, 0x4f) and self.fail_aec_write:
                    raise OSError('sensor NACK')
                self.registers[page, reg] = value
                returned = returned if (page, reg) in ((0, 0x71), (0, 0x72)) else value
                if (page, reg) == (0, 0x4f) and self.lose_aec_ack:
                    self.lose_aec_ack = False
                    raise TimeoutError('write applied, ACK lost')
            return p.CAMERA_REG_RESPONSE.pack(fmt, timing, addr, page, reg,
                                              returned)
        if mid == p.SET_CAMERA_CONTROL:
            control, lines = struct.unpack('<Ii', payload)
            if control != p.CAMERA_EXPOSURE or not 0 <= lines <= 480:
                raise ValueError('invalid exposure control')
            if self.fixed_lines:
                raise ValueError('AEC exposure control unavailable in fixed mode')
            if self.partial_exposure_write:
                self.partial_exposure_write = False
                self.registers[1, 0x2b] = (lines >> 8) & 0x0f
                self.registers[1, 0x2c] = lines & 0xff
                raise OSError('sensor NACK after first exposure level')
            self._write_exposure(lines)
            return b''
        raise AssertionError(f'unexpected command {mid:#x}')


class ManualExposureTests(unittest.TestCase):
    def test_fixed_mode_freezes_and_updates_actual_exposure_lines(self):
        device = CameraDevice()
        session = ManualExposureSession(device)
        state = session.begin()
        self.assertFalse(state.aec_enabled)
        self.assertEqual(state.fixed_lines, 240)
        state = session.set_lines(300)
        self.assertEqual((state.fixed_lines, state.actual_lines), (300, 300))
        self.assertEqual(device.registers[0, 0x03] & 0x0f, 1)
        self.assertEqual(device.registers[0, 0x04], 44)
        self.assertEqual([(device.registers[1, reg], device.registers[1, reg + 1])
                          for reg in range(0x2b, 0x33, 2)], [(0, 240)] * 4)
        self.assertFalse(any(mid == p.SET_CAMERA_CONTROL for mid, _ in device.commands))
        with self.assertRaises(RuntimeError):
            session.set_register(0x13, 0xf0)
        state = session.set_fps(12)
        self.assertEqual((state.fps, state.max_lines, state.fixed_lines), (12, 960, 600))
        self.assertTrue(session.set_aec(True).aec_enabled)
        self.assertEqual(device.registers[0, 0x4f], 0xa5)
        session.end()

    def test_fixed_gain_update_uses_raw_write_and_fresh_readback(self):
        device = CameraDevice()
        session = ManualExposureSession(device)
        session.begin()
        device.commands.clear()
        state = session.set_gain(0x71, 0x50)
        self.assertEqual(state.pre_gain, 0x50)
        self.assertEqual([mid for mid, _ in device.commands],
                         [p.CAMERA_REG_WRITE, p.CAMERA_REG_READ])

    def test_fixed_exposure_update_uses_one_mode_command(self):
        device = CameraDevice()
        session = ManualExposureSession(device)
        session.begin()
        device.commands.clear()
        state = session.set_lines(300)
        self.assertEqual(state.fixed_lines, 300)
        self.assertEqual([mid for mid, _ in device.commands], [p.SET_EXPOSURE_MODE])

    def test_fixed_mode_fps_scales_lines_and_updates_limit(self):
        device = CameraDevice()
        session = ManualExposureSession(device)
        session.begin()
        session.set_lines(400)
        state = session.set_fps(12)
        self.assertEqual((state.fps, state.max_lines, state.fixed_lines, state.actual_lines),
                         (12, 960, 800, 800))
        session.set_lines(600)
        state = session.set_fps(24)
        self.assertEqual((state.fps, state.max_lines, state.fixed_lines, state.actual_lines),
                         (24, 480, 300, 300))
        self.assertEqual(sum(mid == p.SET_CAMERA_FPS for mid, _ in device.commands), 2)

    def test_fixed_gain_registers_restore_on_session_exit(self):
        device = CameraDevice()
        session = ManualExposureSession(device)
        session.begin()
        for reg, field, value in ((0x70, 'global_gain', 0x35),
                                  (0x71, 'pre_gain', 0x50),
                                  (0x72, 'post_gain', 0xb0)):
            state = session.set_gain(reg, value)
            self.assertEqual(getattr(state, field), value)
            self.assertEqual(device.registers[0, reg], value)
        self.assertEqual(state.actual_lines, 240)
        session.end()
        self.assertEqual(tuple(device.registers[0, reg] for reg in (0x70, 0x71, 0x72)),
                         (0x45, 0x60, 0xc0))

    def test_manual_values_bypass_five_level_steps_with_aec_enabled(self):
        self.assertIsNotNone(ManualExposureSession)
        device = CameraDevice()
        session = ManualExposureSession(device)

        state = session.begin()
        self.assertTrue(session.active)
        self.assertEqual((state.fps, state.max_lines, state.configured_lines, state.actual_lines),
                         (24, 480, 240, 240))
        self.assertFalse(state.tuning_enabled)
        self.assertFalse(state.aec_enabled)
        self.assertEqual((state.target_y, state.max_post_gain, state.max_pre_gain),
                         (0x80, 0xc0, 0x60))
        self.assertEqual(device.registers[0, 0x4f], 0xa4)
        writes = [mid for mid, _ in device.commands if mid in
                  (p.SET_IMAGE_TUNING, p.CAMERA_REG_WRITE)]
        self.assertEqual(writes, [p.SET_IMAGE_TUNING])

        self.assertTrue(session.set_aec(True).aec_enabled)

        state = session.set_register(0x13, 0xf0)
        self.assertEqual(state.target_y, 0xf0)
        self.assertEqual(device.registers[1, 0x13], 0xf0)
        state = session.set_register(0x21, 0x40)
        self.assertEqual(state.max_post_gain, 0x40)
        state = session.set_register(0x22, 0xe0)
        self.assertEqual(state.max_pre_gain, 0xe0)
        with self.assertRaises(ValueError):
            session.set_register(0x10, 0xff)

        state = session.set_lines(300)
        self.assertEqual((state.configured_lines, state.actual_lines), (300, 240))
        self.assertEqual([(device.registers[1, reg], device.registers[1, reg + 1])
                          for reg in range(0x2b, 0x33, 2)], [(1, 44)] * 4)
        self.assertEqual(sum(mid == p.SET_CAMERA_CONTROL for mid, _ in device.commands), 1)
        with self.assertRaises(ValueError):
            session.set_lines(481)
        self.assertEqual(sum(mid == p.SET_CAMERA_CONTROL for mid, _ in device.commands), 1)

        self.assertTrue(hasattr(session, 'set_fps'))
        state = session.set_fps(12)
        self.assertEqual((state.fps, state.max_lines, state.configured_lines), (12, 960, 600))
        self.assertEqual(sum(mid == p.SET_CAMERA_FPS for mid, _ in device.commands), 1)
        self.assertTrue(state.aec_enabled)
        self.assertFalse(state.tuning_enabled)

        state = session.end()
        self.assertFalse(session.active)
        self.assertTrue(state.tuning_enabled)
        self.assertTrue(state.aec_enabled)
        self.assertEqual(device.registers[0, 0x4f], 0xa5)

    def test_mode_exit_restores_original_observation_only_state(self):
        self.assertIsNotNone(ManualExposureSession)
        device = CameraDevice(tuning=False, aec=0xa4)
        session = ManualExposureSession(device)
        self.assertFalse(session.begin().aec_enabled)
        state = session.end()
        self.assertFalse(state.tuning_enabled)
        self.assertFalse(state.aec_enabled)
        self.assertEqual(device.registers[0, 0x4f], 0xa4)
        self.assertFalse(any(mid == p.SET_IMAGE_TUNING for mid, _ in device.commands))

    def test_aec_write_failure_restores_automatic_tuning(self):
        self.assertIsNotNone(ManualExposureSession)
        device = CameraDevice()
        device.fail_aec_write = True
        session = ManualExposureSession(device)
        with self.assertRaises(OSError):
            session.begin()
        self.assertFalse(session.active)
        self.assertTrue(device.tuning)
        self.assertEqual(device.registers[0, 0x4f], 0xa5)

    def test_lost_write_ack_is_resolved_by_register_readback(self):
        self.assertIsNotNone(ManualExposureSession)
        device = CameraDevice()
        device.lose_aec_ack = True
        session = ManualExposureSession(device)
        self.assertFalse(session.begin().aec_enabled)
        self.assertTrue(session.active)

    def test_inconsistent_initial_aec_and_tuning_is_rejected(self):
        device = CameraDevice(tuning=True, aec=0xa4)
        session = ManualExposureSession(device)
        with self.assertRaises(RuntimeError):
            session.begin()
        self.assertFalse(session.active)
        self.assertTrue(device.tuning)
        self.assertFalse(any(mid == p.SET_EXPOSURE_MODE for mid, _ in device.commands))

    def test_partial_exposure_write_restores_all_four_previous_levels(self):
        self.assertIsNotNone(ManualExposureSession)
        device = CameraDevice()
        session = ManualExposureSession(device)
        session.begin()
        session.set_aec(True)
        device.partial_exposure_write = True
        with self.assertRaises(OSError):
            session.set_lines(300)
        self.assertEqual([(device.registers[1, reg], device.registers[1, reg + 1])
                          for reg in range(0x2b, 0x33, 2)], [(0, 240)] * 4)
        self.assertFalse(session.uncertain)


if __name__ == '__main__':
    unittest.main()
