import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import unittest
from unittest.mock import patch

from PySide6 import QtCore, QtGui, QtWidgets as Q
from tools.face_detect.cup2_gui.app import LiveView
from tools.smart_door_lock_algo.gui import Workbench


class PreviewRotationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Q.QApplication.instance() or Q.QApplication([])

    def test_pixels_box_and_letterbox_follow_all_four_rotations(self):
        view = LiveView()
        self.addCleanup(view.close)
        view.resize(640, 480)
        view.smooth = False
        image = QtGui.QImage(4, 2, QtGui.QImage.Format_RGB32)
        colors = [QtGui.QColor(c) for c in ('red', 'green', 'blue', 'yellow')]
        for y in range(2):
            for x in range(4):
                image.setPixelColor(x, y, colors[y*2 + x//2])
        view.image = image
        original = image.copy()
        view.show()
        orders = {0: (0,1,2,3), 90: (2,0,3,1), 180: (3,2,1,0), 270: (1,3,0,2)}
        raw_box = QtCore.QRectF(.5, .25, 1, .5)
        expected_boxes = {0: (.5,.25,1,.5), 90: (1.25,.5,.5,1),
                          180: (2.5,1.25,1,.5), 270: (.25,2.5,.5,1)}
        for degrees, order in orders.items():
            with self.subTest(degrees=degrees):
                view.face_box = None
                view.set_rotation(degrees)
                self.app.processEvents()
                target, transform = view._image_layout()
                rendered = view.grab().toImage()
                ratio = rendered.devicePixelRatio()
                pixel = lambda x,y: rendered.pixelColor(round(x*ratio), round(y*ratio))
                for index, (fx,fy) in enumerate(((.25,.25),(.75,.25),(.25,.75),(.75,.75))):
                    self.assertEqual(pixel(target.x()+target.width()*fx, target.y()+target.height()*fy), colors[order[index]])
                self.assertEqual(pixel(5,5), QtGui.QColor('#080d11'))
                sx = target.width() / (2 if degrees in (90,270) else 4)
                sy = target.height() / (4 if degrees in (90,270) else 2)
                x,y,w,h = expected_boxes[degrees]
                expected = QtCore.QRectF(target.x()+x*sx, target.y()+y*sy, w*sx, h*sy)
                self.assertEqual(transform.mapRect(raw_box), expected)
                color = QtGui.QColor('#ffcc66')
                view.face_box = (raw_box, color, .923)
                view.update()
                rendered = view.grab().toImage()
                self.assertEqual(rendered.pixelColor(round(expected.right()*ratio), round(expected.center().y()*ratio)), color)
                self.assertEqual(view.image, original)

    def test_device_orientation_preserves_raw_image_and_is_not_cached(self):
        self.enterContext(patch.object(Workbench, 'settings_application', 'SmartDoorLockRotationTests'))
        settings = QtCore.QSettings('ListenAI', 'SmartDoorLockRotationTests')
        settings.clear()
        self.addCleanup(settings.clear)
        window = Workbench()
        self.addCleanup(window.close)
        window.timer.stop()
        raw = bytes(range(8))
        window.width, window.height, window.gray = 4, 2, raw
        window.preview.image = QtGui.QImage(raw, 4, 2, 4, QtGui.QImage.Format_Grayscale8).copy()
        original = window.preview.image.copy()
        window._set_rotation(270)
        self.assertEqual(window.preview.rotation, 90)
        self.assertEqual(window.gray, raw)
        self.assertEqual(window.preview.image, original)
        self.assertIsNone(window.client)  # Rotation is usable without any device command.
        window.show()
        window.set_preview_mode(True)
        self.assertTrue(window.preview_controls.isHidden())
        window.set_preview_mode(False)
        self.assertFalse(window.preview_controls.isHidden())
        from PIL import Image
        saved = []
        def capture(image, filename, **kwargs):
            saved.append((image.size, image.tobytes(), kwargs['format']))
        with patch.object(Q.QFileDialog, 'getSaveFileName', return_value=('preview.bmp', 'BMP')), \
             patch.object(Image.Image, 'save', autospec=True, side_effect=capture):
            window.save_image()
        self.assertEqual(saved, [((4,2), raw, 'BMP')])
        second = Workbench()
        self.addCleanup(second.close)
        self.assertEqual(second.algorithm_rotation.currentIndex(), -1)
        self.assertEqual(second.preview.rotation, 0)
