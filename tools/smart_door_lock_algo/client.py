"""USB CDC transport for Smart Door Lock Algorithm Lab Debug v1."""
import collections
import struct
import threading
import time
from . import protocol as p

class Client:
    def __init__(self, port, *, timeout=3, cancel_event=None):
        self.metering_events_enabled = False
        self.cancel_event = cancel_event
        import serial
        # CDC ACM only accepts the debug protocol while the host asserts DTR.
        # Set modem-control lines explicitly before opening so pyserial does
        # not leave the device disconnected or in reset while enumerating.
        self.port = serial.Serial()
        self.port.port = port
        self.port.baudrate = 921600
        self.port.timeout = .05
        self.port.write_timeout = 3
        self.port.rtscts = False
        self.port.dsrdtr = False
        self.port.rts = False
        self.port.dtr = True
        self.port.open()
        self.events = collections.deque(maxlen=128)
        self.responses = {}
        self.cv = threading.Condition()
        self.lock = threading.Lock()
        self.done = False
        self.error = None
        self._activity_callback = None
        self._activity_pending = False
        self.seq = 0
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        try:
            body = self.command(p.HELLO, struct.pack('<I', p.VERSION), timeout=timeout)
            if len(body) < 28:
                raise RuntimeError('invalid Debug v1 HELLO response')
            version, self.capabilities, self.width, self.height, self.face_capacity, self.static_width, self.static_height = struct.unpack_from('<7I', body)
            if version != p.VERSION:
                raise RuntimeError('incompatible CUP2 firmware version')
            if self.capabilities & p.CAP_PALM and self.capabilities & p.CAP_PALM_DETAILS:
                self.command(p.PALM_DETAILS, struct.pack('<I', 1))
            self.face_details_enabled = False
            self.face_details_error = None
            if self.capabilities & p.CAP_FACE_DETAILS:
                try:
                    details = self.command(p.SET_FACE_DETAILS, p.encode_face_details(1), timeout=timeout)
                except (RuntimeError, TimeoutError) as exc:
                    self.face_details_error = str(exc)
                else:
                    if details:
                        raise ValueError('invalid face details response')
                    self.face_details_enabled = True
            self.face_algorithm_version = self.palm_algorithm_version = None
            if self.capabilities & p.CAP_ALGORITHM_VERSIONS:
                self.face_algorithm_version, self.palm_algorithm_version = p.parse_algorithm_versions(
                    self.command(p.ALGORITHM_VERSIONS, timeout=timeout),
                    palm_supported=bool(self.capabilities & p.CAP_PALM))
        except Exception:
            self.close()
            raise

    def _read(self):
        decoder = p.Decoder()
        try:
            while not self.done:
                # Drain buffered bytes without waiting for a 64 KiB read to fill.
                # When idle, block for the first byte rather than busy-polling.
                size = min(self.port.in_waiting, 65536) or 1
                frames = decoder.feed(self.port.read(size))
                for frame in frames:
                    with self.cv:
                        if frame.flags & p.FLAG_RESPONSE:
                            self.responses[frame.sequence] = frame
                        elif frame.flags & p.FLAG_EVENT:
                            if frame.message_id == p.METERING_STATE:
                                self.events = collections.deque(
                                    (event for event in self.events if event.message_id != p.METERING_STATE), maxlen=128)
                                if len(self.events) == self.events.maxlen:
                                    continue
                            if len(self.events) == self.events.maxlen and frame.message_id != p.PREVIEW_IMAGE:
                                raise OSError('Debug v1 event queue overflow')
                            if len(self.events) < self.events.maxlen:
                                self.events.append(frame)
                        self.cv.notify_all()
                if frames:
                    self._notify_activity()
        except Exception as exc:
            with self.cv:
                self.error = exc
                self.cv.notify_all()
            self._notify_activity()

    def set_activity_callback(self, callback):
        """Install a reader-thread wakeup; consumers must marshal to their UI thread.

        Notifications coalesce until poll(). An already queued notification may
        outlive detachment, so GUI consumers must check the client identity.
        """
        with self.cv:
            self._activity_callback = callback
            self._activity_pending = False
            ready = bool(self.events) or self.error is not None
        if ready:
            self._notify_activity()

    def _notify_activity(self):
        with self.cv:
            callback = self._activity_callback
            if self.done or callback is None or self._activity_pending:
                return
            self._activity_pending = True
        callback()  # Never call application code while holding the transport lock.

    def command(self, mid, payload=b'', timeout=10):
        with self.lock:
            if self.done:
                raise OSError('connection closed')
            if mid == p.CMD_BIO_BEGIN_BOTH and not self.capabilities & p.CAP_BIO_BOTH:
                raise RuntimeError('设备不支持人脸与掌静脉双路识别')
            if (p.requires_palm(mid, payload) and
                    not self.capabilities & p.CAP_PALM):
                raise RuntimeError('设备不支持掌静脉')
            self.seq = self.seq % 0xffffffff + 1
            seq = self.seq
            if mid == p.SUBSCRIBE and self.metering_events_enabled and self.capabilities & p.CAP_METERING_STATE:
                mask, = struct.unpack('<I', payload)
                payload = struct.pack('<I', mask | p.SUB_METERING_STATE)
            wire = p.encode(mid, seq, payload)
            if self.port.write(wire) != len(wire):
                raise OSError('short serial write')
            deadline = time.monotonic() + timeout
            with self.cv:
                while seq not in self.responses:
                    if self.done or (self.cancel_event is not None and self.cancel_event.is_set()):
                        raise InterruptedError('连接已取消或关闭')
                    if self.error:
                        raise self.error
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError('Debug v1 response timeout')
                    self.cv.wait(min(remaining, .1))
                frame = self.responses.pop(seq)
            if frame.message_id != mid:
                raise ValueError('response message mismatch')
            (status, _), body = p.parse_response(frame.payload)
            if status:
                raise RuntimeError(p.ERRORS[status] if status < len(p.ERRORS) else str(status))
            return body

    def poll(self):
        with self.cv:
            self._activity_pending = False
            events = list(self.events)
            self.events.clear()
            if self.error:
                raise self.error
            return events

    def close(self):
        with self.cv:
            self.done = True
            self._activity_callback = None
            self.cv.notify_all()
        try:
            self.port.cancel_read()
        except Exception:
            pass
        if self.reader.is_alive():
            self.reader.join(timeout=2)
        self.port.close()
