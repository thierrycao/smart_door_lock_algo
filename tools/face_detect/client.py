"""Bounded serial transport, one outstanding command per client."""
import collections
import threading
import time
import struct
from . import protocol as p

class Client:
    def __init__(self, port, *, handshake_timeout=3, cancel_event=None):
        import serial
        self.port = serial.Serial(port, 921600, timeout=.05, write_timeout=3)
        self.cancel_event = cancel_event
        self.events = collections.deque(maxlen=64)
        self.responses = {}
        self.cv = threading.Condition()
        self.command_lock = threading.Lock()
        self.done = False
        self.error = None
        self.seq = 0
        self.reader = threading.Thread(target=self._read, daemon=True)
        try:
            self.port.dtr = True
            self.reader.start()
            info = self.command(p.HELLO, struct.pack('<I', p.VERSION), timeout=handshake_timeout)
            if len(info) != 28 or struct.unpack_from('<I', info)[0] != p.VERSION:
                raise RuntimeError('需要 CUP2 2.2 固件，请配套升级 GUI 与固件')
            _, self.capabilities, self.width, self.height, self.capacity, self.max_width, self.max_height = struct.unpack('<7I', info)
            if not self.capabilities & p.CAP_HOST_FLOW or self.width <= 0 or self.height <= 0:
                raise RuntimeError('设备不支持 CUP2 2.2 业务调度或无效图像尺寸')
        except Exception:
            self.close()
            raise

    def _read(self):
        decoder = p.Decoder()
        try:
            while not self.done:
                for frame in decoder.feed(self.port.read(65536)):
                    with self.cv:
                        if frame.flags & 1:
                            self.responses[frame.sequence] = frame
                            while len(self.responses) > 16: self.responses.pop(next(iter(self.responses)))
                        elif frame.flags & 2:
                            # Preview traffic must not evict terminal registration events.
                            if len(self.events) == self.events.maxlen:
                                victim = next((i for i, event in enumerate(self.events)
                                               if event.message_id == p.PREVIEW_IMAGE), None)
                                if victim is not None:
                                    del self.events[victim]
                                elif frame.message_id == p.PREVIEW_IMAGE:
                                    continue
                                else:
                                    raise OSError('CUP2 control event queue overflow')
                            self.events.append(frame)
                        self.cv.notify_all()
        except Exception as exc:
            with self.cv:
                self.error = exc
                self.cv.notify_all()

    def command(self, mid, payload=b'', timeout=35):
        with self.command_lock:
            if self.done: raise OSError('connection closed')
            if self.cancel_event is not None and self.cancel_event.is_set():
                raise InterruptedError('已取消连接')
            self.seq = self.seq % 0xffffffff + 1
            seq = self.seq
            wire = p.encode(mid, seq, payload)
            if self.port.write(wire) != len(wire): raise OSError('short serial write')
            deadline = time.monotonic() + timeout
            with self.cv:
                while seq not in self.responses:
                    if self.cancel_event is not None and self.cancel_event.is_set():
                        raise InterruptedError('已取消连接')
                    if self.error: raise self.error
                    if self.done: raise OSError('connection closed')
                    remaining = deadline-time.monotonic()
                    if remaining <= 0: raise TimeoutError('CUP2 握手超时，请确认选择算法 CDC 端口，而非烧录/日志串口' if mid == p.HELLO else 'CUP2 response timeout')
                    self.cv.wait(min(remaining, .1))
                frame = self.responses.pop(seq)
            if frame.message_id != mid or len(frame.payload) < 4: raise ValueError('invalid response')
            status, reserved = struct.unpack_from('<HH', frame.payload)
            if status: raise RuntimeError(p.ERRORS[status] if status < len(p.ERRORS) else str(status))
            return frame.payload[4:]

    def poll(self):
        with self.cv:
            events = list(self.events)
            self.events.clear()
            if self.error: raise self.error
            return events

    def close(self):
        self.done = True
        with self.cv: self.cv.notify_all()
        try: self.port.cancel_read()
        except Exception: pass
        if self.reader.is_alive(): self.reader.join(timeout=2)
        self.port.close()
