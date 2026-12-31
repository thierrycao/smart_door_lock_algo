import struct
import unittest
from tools.smart_door_lock_algo import protocol as p

class ProtocolTests(unittest.TestCase):
    def test_face_details_enable_codec(self):
        self.assertEqual(p.CAP_FACE_DETAILS, 1 << 20)
        self.assertEqual(p.SET_FACE_DETAILS, 0x0150)
        for enabled in (0, 1):
            self.assertEqual(p.encode_face_details(enabled), struct.pack('<I', enabled))
        for invalid in (-1, 2, 0x100000000, True, False, 1.0, '1', None):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                p.encode_face_details(invalid)

    def test_face_result_optional_paper_tail_preserves_legacy_fields(self):
        payload = struct.pack('<IIIIiiiiffffiffIfIII',
            8, 11, 0, 1, -5, 6, 30, 40, .875, 1.5, -2.5, 3.5,
            1, .125, .875, 0xffffffff, .75, 1, 1, 9)
        payload += struct.pack('<i5Ifi5I3fif',
            -7, 1, 1, 512, 1, 3, .875, 4, 0, 1, 0, 1, 0, .25, .5, .75, 2, .625)
        legacy = p.parse_result(payload)
        self.assertEqual(len(payload), 152)
        self.assertEqual((legacy['session'], legacy['frame'], legacy['id'], legacy['track_id']),
                         (8, 11, 0xffffffff, -7))
        self.assertEqual((legacy['matched'], legacy['recognized'], legacy['paper_attack']), (1, 1, 0))
        self.assertEqual(legacy['face_valid_score'], .625)
        for attack in (0, 1, 0xffffffff):
            with self.subTest(paper_attack=attack):
                detailed = p.parse_result(payload + struct.pack('<I', attack))
                self.assertEqual(detailed, dict(legacy, paper_attack=attack))
        for length in (0, 151, 153, 155, 157):
            with self.subTest(length=length), self.assertRaisesRegex(ValueError, 'face result size'):
                p.parse_result(bytes(length))

    def test_face_only_algorithm_version_keeps_fixed_wire_shape(self):
        payload = struct.pack('64s64s', b'face.test.moss', b'')
        self.assertEqual(p.parse_algorithm_versions(payload, palm_supported=False), ('face.test.moss', ''))
        for invalid in (payload[:-1], payload + b'\0', bytes(128),
                        payload[:64] + b'\0bad' + bytes(60)):
            with self.subTest(payload=invalid), self.assertRaises(ValueError):
                p.parse_algorithm_versions(invalid, palm_supported=False)
        with self.assertRaises(ValueError):
            p.parse_algorithm_versions(payload)

    def test_algorithm_versions_and_malformed_responses(self):
        valid = struct.pack('64s64s', b'face.test.moss', b'palm.test_moss')
        self.assertEqual(p.parse_algorithm_versions(valid), ('face.test.moss', 'palm.test_moss'))
        for bad in (b'', valid[:-1], valid + b'x', b'x' * 128, bytes(128),
                    b'\xff' + valid[1:], b'a\0b' + bytes(61) + valid[64:]):
            with self.subTest(payload=bad), self.assertRaises(ValueError):
                p.parse_algorithm_versions(bad)

    def test_rotation_codec(self):
        for angle in (0, 90, 180, 270):
            self.assertEqual(p.decode_rotation(p.encode_rotation(angle)), angle)
        for value in (-90, 45, 360, True, 90.0):
            with self.assertRaises(ValueError): p.encode_rotation(value)
        with self.assertRaises(ValueError): p.decode_rotation(struct.pack('<I', 45))
        with self.assertRaises(struct.error): p.decode_rotation(b'')

    def test_extended_face_config_preserves_legacy_prefix_and_integer_bits(self):
        from tools.face_detect import protocol as face
        for value in (1, 5, 17, 0x7fffffff):
            payload = p.checked_face_config(face.DEFAULTS, value)
            self.assertEqual(len(payload), 44)
            self.assertEqual(payload[:40], face.checked_config(face.DEFAULTS))
            self.assertEqual(struct.unpack_from('<I', payload, 40)[0], value)
            self.assertEqual(p.decode_face_config(payload, True)[1], value)
        self.assertEqual(p.decode_face_config(face.checked_config(face.DEFAULTS))[1], 5)
        for invalid in (0, -1, 0x80000000, 2.5, True):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                p.checked_face_config(face.DEFAULTS, invalid)
        with self.assertRaises(struct.error):
            p.decode_face_config(bytes(40), True)

    def test_ext2_face_config_contract_roundtrip_and_legacy_prefix(self):
        from tools.face_detect import protocol as face
        tail = (.865, .95, 1, .5, .4, .3, 10.)
        payload = p.checked_face_config_ext2(p.DEFAULT_FACE_CONFIG, 7, *tail)
        self.assertEqual((p.GET_CONFIG_EXT2, p.SET_CONFIG_EXT2), (0x0125, 0x0126))
        self.assertEqual(p.CAP_FACE_CONFIG_EXT2, 1 << 19)
        self.assertEqual(len(payload), 72)
        self.assertEqual(payload[:44], p.checked_face_config(p.DEFAULT_FACE_CONFIG, 7))
        self.assertEqual(payload[:40], face.checked_config(p.DEFAULT_FACE_CONFIG))
        expected_tail = struct.unpack('<ffIffff', struct.pack('<ffIffff', *tail))
        self.assertEqual(struct.unpack_from('<ffIffff', payload, 44), expected_tail)
        prefix = p.FACE_CONFIG_EXT.unpack(payload[:44])
        values, block, decoded = p.decode_face_config_ext2(payload)
        self.assertEqual(values, prefix[:10])
        self.assertEqual(block, 7)
        self.assertEqual(decoded, expected_tail)
        self.assertEqual(p.FACE_CONFIG_EXT2.size, 72)

        for truncated in (payload[:44], payload[:71], payload + b'x'):
            with self.subTest(length=len(truncated)), self.assertRaises(struct.error):
                p.decode_face_config_ext2(truncated)
        with self.assertRaises(struct.error):
            p.decode_face_config(payload)
        with self.assertRaises(struct.error):
            p.decode_face_config(payload, True)

        broken = bytearray(payload)
        struct.pack_into('<I', broken, 40, 0)
        with self.assertRaises(ValueError):
            p.decode_face_config_ext2(bytes(broken))
        struct.pack_into('<I', broken, 40, 0x80000000)
        with self.assertRaises(ValueError):
            p.decode_face_config_ext2(bytes(broken))

    def test_ext2_face_config_rejects_invalid_new_values(self):
        base = list(p.DEFAULT_FACE_CONFIG_EXT2)
        for index, bad in ((0, float('nan')), (0, -0.1), (0, 1.1), (1, float('inf')),
                           (1, -0.1), (1, 1.1), (3, float('nan')), (3, 1.1),
                           (4, -1.), (5, float('inf')), (2, True), (2, 2), (2, -1),
                           (6, 0.), (6, -1.), (6, float('nan')), (6, float('inf'))):
            tail = base[:]
            tail[index] = bad
            with self.subTest(index=index, invalid=bad), self.assertRaises(ValueError):
                p.checked_face_config_ext2(p.DEFAULT_FACE_CONFIG, 5, *tail)
        reversed_tail = base[:]
        reversed_tail[0], reversed_tail[1] = reversed_tail[1], reversed_tail[0]
        with self.assertRaises(ValueError):
            p.checked_face_config_ext2(p.DEFAULT_FACE_CONFIG, 5, *reversed_tail)
        with self.assertRaises(ValueError):
            p.checked_face_config_ext2(p.DEFAULT_FACE_CONFIG, 0, *base)

    def test_ext2_face_config_defaults_are_checked(self):
        tail = p.DEFAULT_FACE_CONFIG_EXT2
        self.assertEqual(tail, (.865, .95, 1, .65, .5, .5, 14.))
        payload = p.checked_face_config_ext2(p.DEFAULT_FACE_CONFIG, p.DEFAULT_RECOG_BLOCK_SIZE, *tail)
        self.assertEqual(len(payload), 72)
        self.assertEqual(payload[44:], struct.pack('<ffIffff', *tail))

    def test_both_business_policy_is_two_recognize_records(self):
        payload = p.BusinessPolicy().encode_both()
        self.assertEqual(len(payload), 120)
        face = struct.unpack_from('<2I', payload, 0)
        palm = struct.unpack_from('<2I', payload, 60)
        self.assertEqual(face, (p.ALGO_FACE, 2))
        self.assertEqual(palm, (p.ALGO_PALM, 2))
        self.assertTrue(p.requires_palm(p.CMD_BIO_BEGIN_BOTH, payload))
        self.assertEqual(p.CAP_BIO_BOTH, 1 << 21)

    def test_nine_level_exposure_profile_roundtrip_and_validation(self):
        values = (40, 60, 90, 135, 200, 300, 450, 660, 960)
        payload = p.encode_tuning_profile(values)
        self.assertEqual(p.GET_TUNING_PROFILE, 0x0153)
        self.assertEqual(p.SET_TUNING_PROFILE, 0x0154)
        self.assertEqual(p.CAP_TUNING_PROFILE, 1 << 25)
        self.assertEqual(len(payload), 36)
        self.assertEqual(p.decode_tuning_profile(payload), values)
        for invalid in ((0,) * 9, (1,) * 8, (1,) * 8 + (4096,), (True,) + (1,) * 8):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                p.encode_tuning_profile(invalid)
        for invalid in (payload[:-1], payload + b'\\0'):
            with self.subTest(length=len(invalid)), self.assertRaises(ValueError):
                p.decode_tuning_profile(invalid)

    def test_image_static_field_semantics(self):
        payload = struct.pack('<5I', 4, 8, 1, 2, 2) + b'abcd'
        info, pixels = p.parse_image(payload)
        self.assertEqual(info, (4, 8, 1, 2, 2))
        self.assertEqual(pixels, b'abcd')

    def test_device_business_policy(self):
        payload = p.BusinessPolicy().encode(p.ALGO_PALM, 3)
        self.assertEqual(len(payload), 60)
        self.assertEqual(struct.unpack_from('<6I', payload), (2, 3, 60, 8, 10, 2))
        self.assertAlmostEqual(struct.unpack_from('<f', payload, 28)[0], .9)
        self.assertAlmostEqual(struct.unpack_from('<f', payload, 56)[0], .8)
        for policy in (p.BusinessPolicy(confirm_frames=61), p.BusinessPolicy(pose_degrees=float('nan')),
                       p.BusinessPolicy(match_threshold=float('inf')), p.BusinessPolicy(timeout_ms=0)):
            with self.assertRaises(ValueError):
                policy.encode(1, 1)

    def test_device_business_event_identity_zero(self):
        event = p.parse_business(struct.pack('<15I', 8, 10, 2, 2, 2, 3, 0, 2, 2, 1, 2, 0, 0, 0, 0))
        self.assertEqual(event['outcome_name'], 'recognized')
        self.assertEqual(event['identity'], 0)
        with self.assertRaises(ValueError):
            p.parse_business(bytes(59))

    def test_deployed_transport_constants(self):
        self.assertEqual(p.MAGIC, b'CUP2')
        self.assertEqual(p.VERSION, 0x00020002)
        self.assertEqual(p.CAP_HOST_FLOW, 4)

    def test_camera_register_capabilities_and_payloads(self):
        payload = struct.pack('<6I', 1, 0, 0x21, 0xfe, 3, 3)
        payload += struct.pack('<6I', p.CAMERA_BRIGHTNESS, 0, 0xd5, 1, 0, 0xff)
        payload += struct.pack('<6I', p.CAMERA_CONTRAST, 0, 0xd3, 1, 0, 0xff)
        payload += struct.pack('<6I', p.CAMERA_SHARPNESS, 0, 0x95, 3, 0, 0xff)
        caps = p.parse_camera_register_caps(payload)
        self.assertEqual((caps.slave_addr, caps.page_mask), (0x21, 3))
        self.assertTrue(caps.supports_format(0))
        self.assertFalse(caps.supports_format(1))
        request = p.encode_camera_register_request(0, p.REG_TIMING_IMMEDIATE, 0x21, 0, 0xd5, 0x20)
        self.assertEqual(len(request), 24)
        with self.assertRaises(ValueError):
            p.encode_camera_register_request(6, p.REG_TIMING_IMMEDIATE, 0x21, 0, 0xd5, 0x20)
        with self.assertRaises(ValueError):
            p.parse_camera_register_caps(payload[:-1])

    def test_measure_window_and_fps_helpers(self):
        self.assertEqual(p.CAP_PALM_DETAILS, 1 << 7)
        self.assertEqual(p.CAP_CAMERA_MEASURE_WINDOW, 1 << 11)
        caps = [getattr(p, key) for key in vars(p) if key.startswith('CAP_')]
        self.assertEqual(len(caps), len(set(caps)))
        self.assertTrue(p.decode_measure_window_enabled(p.encode_measure_window_enabled(True)))
        self.assertFalse(p.decode_measure_window_enabled(p.encode_measure_window_enabled(False)))
        self.assertEqual(p.decode_camera_fps(p.encode_camera_fps(24)), 24)
        with self.assertRaises(ValueError):
            p.encode_camera_fps(0)

    def test_image_tuning_enabled_codec(self):
        for enabled in (False, True):
            self.assertEqual(p.decode_image_tuning_enabled(
                p.encode_image_tuning_enabled(enabled)), enabled)
        for value in (0, 1, 2.0, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                p.encode_image_tuning_enabled(value)
        for payload in (b'', b'\x00\x00\x00', struct.pack('<I', 2), struct.pack('<2I', 0, 0)):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                p.decode_image_tuning_enabled(payload)

    def test_fixed_exposure_mode_codec(self):
        self.assertEqual(p.GET_EXPOSURE_MODE, 0x013d)
        self.assertEqual(p.SET_EXPOSURE_MODE, 0x013e)
        self.assertEqual(p.CAP_FIXED_EXPOSURE, 1 << 16)
        self.assertEqual(p.encode_exposure_mode(p.EXPOSURE_FIXED, 300),
                         struct.pack('<2I', 1, 300))
        self.assertEqual(p.encode_exposure_mode(p.EXPOSURE_FIXED, 0),
                         struct.pack('<2I', 1, 0))
        self.assertEqual(p.encode_exposure_mode(p.EXPOSURE_AUTO, 0),
                         struct.pack('<2I', 0, 0))
        self.assertEqual(p.parse_exposure_mode(struct.pack('<5I', 1, 300, 300, 480, 24)),
                         {'mode': 1, 'fixed_lines': 300, 'actual_lines': 300,
                          'max_lines': 480, 'fps': 24})
        for mode, lines in ((2, 0), (0, 10), (1, 4096), (True, 0)):
            with self.subTest(mode=mode, lines=lines), self.assertRaises(ValueError):
                p.encode_exposure_mode(mode, lines)
        with self.assertRaises(ValueError):
            p.parse_exposure_mode(bytes(19))
        for payload in (struct.pack('<5I', 1, 0, 0, 480, 24),
                        struct.pack('<5I', 0, 240, 240, 480, 24),
                        struct.pack('<5I', 1, 500, 500, 480, 24)):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                p.parse_exposure_mode(payload)

    def test_camera_timing_capabilities(self):
        self.assertEqual(p.decode_camera_fps(p.encode_camera_fps(13)), 13)
        payload = struct.pack('<3I', 12000000, 12, 2)
        payload += struct.pack('<3I', 12, 1200, 512)
        payload += struct.pack('<3I', 6, 600, 1512)
        caps = p.parse_camera_timing_caps(payload)
        self.assertEqual(caps['xclk_hz'], 12000000)
        self.assertEqual([item['fps'] for item in caps['entries']], [12, 6])

    def test_fragmentation_and_noise_resync(self):
        wire = p.encode(p.HELLO, 1, struct.pack('<I', p.VERSION))
        d = p.Decoder(); frames = []
        for byte in wire:
            frames.extend(d.feed(bytes([byte])))
        self.assertEqual(frames, [p.Frame(p.HELLO, 0, 1, struct.pack('<I', p.VERSION))])
        self.assertEqual(len(p.Decoder().feed(b'noise' + wire + wire)), 2)

    def test_invalid_length_is_skipped(self):
        bad = p.HEADER.pack(p.MAGIC, p.STATUS, 0, p.MAX_PAYLOAD + 1, 2)
        good = p.encode(p.STATUS, 3)
        self.assertEqual(p.Decoder().feed(bad + good), [p.Frame(p.STATUS, 0, 3, b'')])

    def test_image_shape(self):
        payload = struct.pack('<5I', 1, 2, p.ALGO_FACE, 2, 2) + b'abcd'
        key, pixels = p.parse_image(payload)
        self.assertEqual(key, (1, 2, p.ALGO_FACE, 2, 2))
        self.assertEqual(pixels, b'abcd')
        with self.assertRaises(ValueError):
            p.parse_image(payload[:-1])

    def test_threshold(self):
        self.assertEqual(p.checked_threshold('0.5'), .5)
        with self.assertRaises(ValueError):
            p.checked_threshold(float('nan'))

    def test_palm_result(self):
        payload = struct.pack('<IIIiiiifiIII', 4, 2, 1, 10, 20, 30, 40,
                              .75, -1, 256, 0, 0)
        result = p.parse_palm_result(payload)
        self.assertEqual((result['session'], result['frame']), (4, 2))
        self.assertEqual(result['id'], -1)
        self.assertEqual(result['score'], .75)
        self.assertEqual(result['feature_count'], 256)
        extended = payload[:48] + struct.pack('<II3fI', 1, 7, .8, .6, .2, 1)
        result = p.parse_palm_result(extended)
        self.assertEqual(result['candidate_id'], 7)
        self.assertAlmostEqual(result['compare_score'], .8)
        self.assertAlmostEqual(result['second_score'], .6)
        self.assertAlmostEqual(result['margin'], .2)
        self.assertEqual(result['matched'], 1)
        result = p.parse_palm_result(extended + struct.pack('<I2f', 1, .9, .8))
        self.assertEqual(result['hand_side'], 1)
        self.assertAlmostEqual(result['quality_score'], .8)
        detail_payload = extended + struct.pack('<I2f2fI', 2, .9, .8, .14, .12, 1)
        detailed = p.parse_palm_result(detail_payload)
        self.assertAlmostEqual(detailed['area_ratio'], .14)
        self.assertEqual(detailed['fully_visible'], 1)
        points = struct.pack('<I', 2)
        points += struct.pack('<iiff', 11, 22, .91, .8)
        points += struct.pack('<iiff', 33, 44, .81, .7)
        points += bytes(5 * 16)
        raw = detail_payload + points
        parsed = p.parse_palm_result(raw)
        self.assertEqual(len(parsed['keypoints']), 2)
        self.assertEqual((parsed['keypoints'][0]['x'], parsed['keypoints'][1]['y']), (11, 44))
        self.assertAlmostEqual(parsed['keypoints'][0]['visible'], .8)
        with self.assertRaises(ValueError):
            p.parse_palm_result(payload[:-1])

    def test_extended_business_event_scores(self):
        payload = struct.pack('<15I', 8, 10, 2, 2, 2, 3, 0, 2, 2, 1, 2, 0, 0, 0, 0)
        payload += struct.pack('<IfIff', 7, .8, 1, .6, .2)
        result = p.parse_business(payload)
        self.assertEqual(result['candidate_id'], 7)
        self.assertAlmostEqual(result['second_score'], .6)
        self.assertAlmostEqual(result['margin'], .2)
        detail = p.parse_business(payload + struct.pack('<I3f2I', 2, .9, .8, .95, 12, 8))
        self.assertEqual((detail['hand_side'], detail['valid_samples'], detail['palm_reason']), (2, 12, 8))

    def test_register_image_chunk_encoding(self):
        self.assertEqual(p.REGISTER_IMAGE_CHUNK, 0x0152)
        self.assertEqual(p.CAP_IMAGE_UPLOAD_CHUNKED, 1 << 23)
        self.assertEqual(p.CAP_BIO_PALM_FIRST_FACE, 1 << 24)
        for width, height, expected_chunks in ((320, 240, 20), (640, 480, 80)):
            with self.subTest(size=(width, height)):
                pixels = bytes((i * 17 + 3) & 0xff for i in range(width * height))
                chunks = p.encode_image_chunks(width, height, pixels)
                self.assertEqual(len(chunks), expected_chunks)
                reassembled = bytearray()
                expected_offset = 0
                for chunk in chunks:
                    self.assertLessEqual(len(chunk), 4096)
                    w, h, offset, total = p.IMAGE_CHUNK_HEADER.unpack_from(chunk, 0)
                    data = chunk[p.IMAGE_CHUNK_HEADER.size:]
                    self.assertEqual((w, h, offset, total), (width, height, expected_offset, width * height))
                    self.assertEqual(len(data), 3840)
                    reassembled.extend(data)
                    expected_offset += len(data)
                self.assertEqual(bytes(reassembled), pixels)
        # Non-divisible chunk size produces a short final chunk.
        pixels = bytes(range(100))
        chunks = p.encode_image_chunks(10, 10, pixels, chunk_size=30)
        self.assertEqual([len(c) - p.IMAGE_CHUNK_HEADER.size for c in chunks], [30, 30, 30, 10])
        self.assertEqual(b''.join(c[p.IMAGE_CHUNK_HEADER.size:] for c in chunks), pixels)
        for args in ((0, 10, b''), (10, 0, b''), (10, 10, bytes(99)), (10, 10, bytes(100), 0),
                     (10, 10, bytes(100), 4085), (True, 10, bytes(100))):
            with self.subTest(args=args), self.assertRaises(ValueError):
                p.encode_image_chunks(*args)

if __name__ == '__main__':
    unittest.main()
