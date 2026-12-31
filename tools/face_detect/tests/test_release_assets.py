import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import struct
from tools.face_detect import protocol as p
from tools.face_detect.cup2_gui.recorder import Recorder


class ReleaseTests(unittest.TestCase):
    def test_all_tts_assets_match_manifest(self):
        root=Path(__file__).resolve().parents[1]/'cup2_gui/assets/tts'
        items=json.loads((root/'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(len(items),16)
        for item in items.values():
            self.assertEqual(hashlib.sha256((root/item['file']).read_bytes()).hexdigest(),item['sha256'])

    def test_vga_recording_keeps_same_frame_in_distinct_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            r=Recorder(tmp,dict(width=640,height=480))
            pixels=bytes(range(256)) * 1200
            for session in (1,2):
                r.add(p.Frame(p.IMAGE,2,0,struct.pack('<5I',session,1,0,640,480)+pixels))
            r.add(dict(event='end',outcome='timeout'))
            r.close(True)
            self.assertTrue(r.complete)
            self.assertEqual(len(list(r.path.glob('*.bmp'))),2)
            from PIL import Image
            for file in r.path.glob('*.bmp'):
                with Image.open(io.BytesIO(file.read_bytes())) as image:
                    self.assertEqual(image.format, 'BMP')
                    self.assertEqual(image.size, (640,480))
                    self.assertEqual(image.convert('L').tobytes(), pixels)
            self.assertEqual(len((r.path/'events.jsonl').read_text().splitlines()),3)

    def test_speech_rate_limit_and_mute(self):
        from PySide6.QtWidgets import QApplication
        from tools.face_detect.cup2_gui.speech import Speech
        app=QApplication.instance() or QApplication([])
        from unittest.mock import MagicMock
        with patch('tools.face_detect.cup2_gui.speech.QtMultimedia.QMediaPlayer') as player, \
             patch('tools.face_detect.cup2_gui.speech.QtMultimedia.QAudioOutput'):
            player.return_value.playbackState.return_value=-1
            speech=Speech(None,MagicMock())
            with patch('tools.face_detect.cup2_gui.speech.time.monotonic',return_value=10):
                speech.play('recognized',terminal=True)
                speech.play('recognized',terminal=True)
            self.assertEqual(player.return_value.play.call_count,1)
            speech.mute(True)
            speech.play('timeout',terminal=True)
            self.assertEqual(player.return_value.play.call_count,1)
