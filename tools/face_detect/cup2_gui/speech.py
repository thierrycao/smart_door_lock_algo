"""Bundled MP3 playback; audio failures never block acquisition or UI."""
import json
import time
from pathlib import Path
from PySide6 import QtCore, QtMultimedia


class Speech:
    def __init__(self, parent, log):
        self.root = Path(__file__).parent / 'assets/tts'
        self.log = log
        self.muted = False
        self.last = {}
        try:
            self.manifest = json.loads((self.root / 'manifest.json').read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            self.manifest = {}
            log(f'语音清单不可用：{exc}')
        self.player = QtMultimedia.QMediaPlayer(parent)
        self.output = QtMultimedia.QAudioOutput(parent)
        self.player.setAudioOutput(self.output)
        self.player.errorOccurred.connect(lambda *_: log(f'语音不可用：{self.player.errorString()}'))

    def play(self, key, terminal=False):
        if self.muted:
            return
        now = time.monotonic()
        if now - self.last.get(key, -10) < 3:
            return
        if not terminal and self.player.playbackState() == QtMultimedia.QMediaPlayer.PlayingState:
            return
        item = self.manifest.get(key)
        if not item or not (self.root / item['file']).is_file():
            self.last[key] = now
            self.log(f'缺少语音：{key}')
            return
        self.last[key] = now
        self.player.stop()
        self.player.setSource(QtCore.QUrl.fromLocalFile(str(self.root / item['file'])))
        self.player.play()

    def mute(self, muted):
        self.muted = muted
        if muted:
            self.player.stop()
