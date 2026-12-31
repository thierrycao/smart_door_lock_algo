import json
import struct
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from tools.smart_door_lock_algo.camera_presets import CameraPreset, PresetStore


class PresetReadDevice:
    def __init__(self, exposure=480, fps=24):
        self.fps = fps
        self.commands = []
        self.registers = {(0, 0xd3): 0x20, (0, 0xd4): 0x60,
                          (0, 0xd5): 0, (1, 0x13): 240, (1, 0x21): 240,
                          (1, 0x22): 240, (0, 3): 3, (0, 4): 0}
        self.set_exposure(exposure)

    def set_exposure(self, value):
        for reg in range(0x2b, 0x33, 2):
            self.registers[1, reg] = value >> 8
            self.registers[1, reg + 1] = value & 255

    def command(self, mid, payload=b''):
        from tools.smart_door_lock_algo import protocol as p
        self.commands.append((mid, payload))
        if mid == p.CAMERA_REG_READ:
            fields = list(struct.unpack('<6I', payload))
            fields[5] = self.registers[fields[3], fields[4]]
            return struct.pack('<6I', *fields)
        if mid == p.GET_CAMERA_FPS:
            return struct.pack('<I', self.fps)
        if mid == p.GET_MEASURE_WINDOW:
            return struct.pack('<I', 1)
        raise AssertionError(f'Unexpected command {mid}')


class CameraPresetTests(unittest.TestCase):
    def test_failed_atomic_save_preserves_previous_presets(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'presets.json'
            store = PresetStore(path)
            store.save([CameraPreset('original')])
            original = path.read_bytes()
            for operation in ('os.fsync', 'os.replace'):
                with patch('tools.smart_door_lock_algo.camera_presets.' + operation,
                           side_effect=OSError('disk error')):
                    with self.assertRaises(OSError):
                        store.save([CameraPreset('replacement')])
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(list(Path(directory).glob('*.tmp')), [])
                self.assertEqual(store.load()[0].name, 'original')
            path.write_text('{invalid')
            with self.assertRaises(ValueError):
                store.load()
            self.assertEqual(path.read_text(), '{invalid')

    def test_read_device_values_uses_registers_and_never_writes(self):
        import struct
        from tools.smart_door_lock_algo import protocol as p
        from tools.smart_door_lock_algo.camera_presets import read_device_values
        device = PresetReadDevice()
        values = read_device_values(device)
        self.assertEqual(values, dict(contrast_d3=0x20, contrast_center_d4=0x60,
            brightness_d5=0, target_y=240,
            max_post_gain=240, max_pre_gain=240, exposure_lines=480,
            fps=24))
        reads = [struct.unpack('<6I', payload)[3:5] for mid, payload in device.commands
                 if mid == p.CAMERA_REG_READ]
        self.assertFalse(any(addr in ((0, 3), (0, 4)) for addr in reads))
        self.assertTrue(all((1, reg) in reads for reg in range(0x2b, 0x33)))
        self.assertNotIn(p.GET_MEASURE_WINDOW, [mid for mid, _ in device.commands])

    def test_legacy_window_switch_is_not_part_of_new_presets(self):
        for enabled in (False, True):
            preset = CameraPreset.from_dict({'name': 'legacy', 'dynamic_measure_window': enabled})
            self.assertNotIn('dynamic_measure_window', preset.to_dict())

    def test_mismatched_levels_are_rejected(self):
        from tools.smart_door_lock_algo.camera_presets import read_device_values, read_configured_exposure
        for read in (read_device_values, read_configured_exposure):
            device = PresetReadDevice()
            device.registers[1, 0x32] = 0
            with self.assertRaisesRegex(ValueError, '不一致'):
                read(device)

    def test_actual_exposure_masks_high_bits_and_never_uses_p1(self):
        from tools.smart_door_lock_algo import protocol as p
        from tools.smart_door_lock_algo.camera_presets import read_actual_exposure
        for value in (0, 480, 768, 960, 4095):
            device = PresetReadDevice()
            device.registers[0, 3] = 0xf0 | (value >> 8)
            device.registers[0, 4] = value & 255
            self.assertEqual(read_actual_exposure(device), value)
            self.assertTrue(all(mid == p.CAMERA_REG_READ for mid, _ in device.commands))
            self.assertEqual([struct.unpack('<6I', data)[3:5] for _, data in device.commands],
                             [(0, 3), (0, 4), (0, 3)])

    def test_actual_exposure_retries_torn_word_and_rejects_unstable_read(self):
        from tools.smart_door_lock_algo.camera_presets import read_actual_exposure
        with patch('tools.smart_door_lock_algo.camera_presets._read_register',
                   side_effect=[3, 0xe0, 1, 1, 0xe0, 1]):
            self.assertEqual(read_actual_exposure(object()), 480)
        with patch('tools.smart_door_lock_algo.camera_presets._read_register',
                   side_effect=[3, 0xe0, 1] * 3):
            with self.assertRaisesRegex(ValueError, '实际曝光'):
                read_actual_exposure(object())

    def test_fps_change_retries_whole_preset(self):
        from tools.smart_door_lock_algo import protocol as p
        from tools.smart_door_lock_algo.camera_presets import read_device_values
        device = PresetReadDevice(exposure=768, fps=15)
        original = device.command
        fps_reads = 0
        def command(mid, payload=b''):
            nonlocal fps_reads
            if mid == p.GET_CAMERA_FPS:
                fps_reads += 1
                if fps_reads == 2:
                    device.fps = 24
                    device.set_exposure(480)
            return original(mid, payload)
        device.command = command
        values = read_device_values(device)
        self.assertEqual((values['fps'], values['exposure_lines']), (24, 480))
        self.assertEqual(fps_reads, 4)

    def test_exposure_change_mid_word_retries(self):
        from tools.smart_door_lock_algo import protocol as p
        from tools.smart_door_lock_algo.camera_presets import read_configured_exposure
        device = PresetReadDevice(exposure=768)
        original = device.command
        high_reads = 0
        def command(mid, payload=b''):
            nonlocal high_reads
            if mid == p.CAMERA_REG_READ and struct.unpack('<6I', payload)[3:5] == (1, 0x2b):
                high_reads += 1
                if high_reads == 2:
                    device.set_exposure(480)
            return original(mid, payload)
        device.command = command
        self.assertEqual(read_configured_exposure(device), 480)

    def test_exposure_high_nibble_and_zero(self):
        from tools.smart_door_lock_algo.camera_presets import read_configured_exposure
        for value in (0, 480, 768, 960, 1152, 4095):
            device = PresetReadDevice(exposure=value)
            for reg in range(0x2b, 0x33, 2):
                device.registers[1, reg] |= 0xf0
            self.assertEqual(read_configured_exposure(device), value)

    def test_defaults_and_operations_use_p1_target_y(self):
        preset = CameraPreset('test')
        self.assertEqual(preset.register_operations(), [(0, 0xd3, 0x40), (0, 0xd4, 0x80),
                                                        (0, 0xd5, 0x00), (1, 0x13, 0x80),
                                                        (1, 0x21, 0xc0), (1, 0x22, 0x60)])

    def test_legacy_presets_default_contrast_and_validate_new_bytes(self):
        legacy = CameraPreset('legacy').to_dict()
        del legacy['contrast_d3'], legacy['contrast_center_d4']
        preset = CameraPreset.from_dict(legacy)
        self.assertEqual((preset.contrast_d3, preset.contrast_center_d4), (0x40, 0x80))
        for field in ('contrast_d3', 'contrast_center_d4'):
            for invalid in (-1, 256, True):
                with self.assertRaises(ValueError):
                    CameraPreset.from_dict(dict(legacy, **{field: invalid}))

    def test_dynamic_exposure_range_and_scaling(self):
        from tools.smart_door_lock_algo.camera_presets import exposure_limit, scale_exposure
        for fps, limit in ((24, 480), (20, 576), (15, 768), (12, 960), (10, 1152), (1, 4095)):
            self.assertEqual(exposure_limit(fps), limit)
            CameraPreset('valid', fps=fps, exposure_lines=limit).validate()
            with self.assertRaises(ValueError):
                CameraPreset('invalid', fps=fps, exposure_lines=limit+1).validate()
        self.assertEqual(scale_exposure(240, 24, 12), 480)
        self.assertEqual(scale_exposure(480, 12, 24), 240)
        self.assertEqual(scale_exposure(0, 24, 12), 0)

    def test_range_validation(self):
        with self.assertRaises(ValueError):
            CameraPreset('bad', fps=0).validate()
        with self.assertRaises(ValueError):
            CameraPreset('bad', target_y=0x100).validate()

    def test_store_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'presets.json'
            store = PresetStore(path)
            presets = [CameraPreset('a'), CameraPreset('b', fps=10,
                       contrast_d3=0x80, contrast_center_d4=0xff)]
            store.save(presets)
            loaded = store.load()
            self.assertEqual([item.name for item in loaded], ['a', 'b'])
            self.assertEqual(loaded[1].fps, 10)
            self.assertEqual((loaded[1].contrast_d3, loaded[1].contrast_center_d4), (0x80, 0xff))
            self.assertEqual(json.loads(path.read_text())['version'], 1)


if __name__ == '__main__':
    unittest.main()
