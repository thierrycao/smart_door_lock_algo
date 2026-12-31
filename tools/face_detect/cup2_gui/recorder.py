"""Bounded background recording of camera frames, results and control events."""
from datetime import datetime
import json
from pathlib import Path
import queue
import struct
import threading
import time
import uuid
from PIL import Image
from tools.face_detect import protocol as p


class Recorder:
    def __init__(self, directory, metadata=None, *, image_ids=None, result_parsers=None):
        self.image_ids = image_ids or (p.IMAGE, p.PREVIEW_IMAGE)
        self.result_parsers = result_parsers or {p.RESULT: p.parse_result}
        name = datetime.now().strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:8]
        self.path = Path(directory).expanduser() / name
        self.path.mkdir(parents=True, exist_ok=False)
        self.queue = queue.Queue(maxsize=64)
        self.error = None
        self.closed = False
        self.complete = False
        self.frames = 0
        self.algorithm_frames = 0
        self.events = 0
        self.metadata = metadata or {}
        self.thread = threading.Thread(target=self._run, name='face-recorder', daemon=True)
        self.thread.start()

    def add(self, frame):
        if self.closed:
            raise RuntimeError('录制已结束')
        if self.error:
            raise self.error
        try:
            self.queue.put_nowait((time.time(), frame))
        except queue.Full:
            self.error = RuntimeError('磁盘写入跟不上采集速度，录制已中断')
            raise self.error

    def _run(self):
        try:
            with (self.path / 'events.jsonl').open('w', encoding='utf-8') as log:
                while True:
                    item = self.queue.get()
                    if item is None:
                        break
                    timestamp, frame = item
                    if isinstance(frame, dict):
                        log.write(json.dumps(dict(time=timestamp, business=frame), ensure_ascii=False) + '\n')
                        log.flush()
                        self.events += 1
                        continue
                    row = dict(time=timestamp, message_id=frame.message_id,
                               sequence=frame.sequence, flags=frame.flags)
                    if frame.message_id in self.image_ids:
                        key, gray = p.parse_image(frame.payload)
                        width, height = struct.unpack_from('<2I', frame.payload, 12)
                        filename = f'{key[0]:08d}-{key[1]:08d}-{key[2]}.bmp'
                        with Image.frombytes('L', (width, height), gray) as image:
                            image.save(self.path / filename, format='BMP')
                        row.update(session=key[0], frame=key[1], static=key[2], image=filename,
                                   algorithm_processed=frame.message_id != p.PREVIEW_IMAGE)
                        self.frames += 1
                        if frame.message_id != p.PREVIEW_IMAGE:
                            self.algorithm_frames += 1
                    elif frame.message_id in self.result_parsers:
                        row['result'] = self.result_parsers[frame.message_id](frame.payload)
                    else:
                        row['words'] = list(struct.unpack('<' + 'I' * (len(frame.payload) // 4), frame.payload))
                    log.write(json.dumps(row, ensure_ascii=False) + '\n')
                    log.flush()
                    self.events += 1
        except Exception as exc:
            self.error = exc

    def close(self, complete=False):
        if self.closed:
            return
        self.closed = True
        while self.thread.is_alive():
            try:
                self.queue.put(None, timeout=.1)
                break
            except queue.Full:
                continue
        self.thread.join()
        self.complete = complete and self.error is None
        (self.path / 'summary.json').write_text(json.dumps(dict(
            complete=self.complete, frames=self.frames, algorithm_frames=self.algorithm_frames,
            events=self.events, metadata=self.metadata,
            error=str(self.error) if self.error else None), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
