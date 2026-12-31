import unittest

from PIL import Image, ImageOps
from tools.smart_door_lock_algo.registration_image import prepare_image


class RegistrationImageTests(unittest.TestCase):
    def test_asymmetric_pixels_rotate_to_camera_direction(self):
        expected = {0: [1, 2, 3, 4, 5, 6], 90: [5, 3, 1, 6, 4, 2],
                    180: [6, 5, 4, 3, 2, 1], 270: [2, 4, 6, 1, 3, 5]}
        for angle, values in expected.items():
            size = (2, 3) if angle in (90, 270) else (3, 2)
            source = Image.frombytes('L', size, bytes(range(1, 7)))
            original = source.tobytes()
            self.assertEqual(prepare_image(source, 3, 2, angle), bytes(values))
            self.assertEqual(source.tobytes(), original)

    def test_wire_dimensions_and_inverse_restore_upright_crop(self):
        source = Image.frombytes('L', (17, 11), bytes(range(187)))
        for width, height in ((320, 240), (640, 480)):
            for angle in (0, 90, 180, 270):
                wire = prepare_image(source, width, height, angle)
                self.assertEqual(len(wire), width * height)
                image = Image.frombytes('L', (width, height), wire)
                if angle:
                    image = image.transpose({90: Image.Transpose.ROTATE_90,
                                             180: Image.Transpose.ROTATE_180,
                                             270: Image.Transpose.ROTATE_270}[angle])
                size = (height, width) if angle in (90, 270) else (width, height)
                self.assertEqual(image.tobytes(), ImageOps.fit(source, size).tobytes())

    def test_exif_orientation_is_normalized_before_camera_rotation(self):
        source = Image.frombytes('L', (2, 3), bytes(range(1, 7)))
        source.getexif()[274] = 6
        self.assertEqual(prepare_image(source, 3, 2, 0), bytes([5, 3, 1, 6, 4, 2]))

    def test_invalid_orientation_is_rejected(self):
        with self.assertRaises(ValueError):
            prepare_image(Image.new('L', (2, 2)), 2, 2, 45)
