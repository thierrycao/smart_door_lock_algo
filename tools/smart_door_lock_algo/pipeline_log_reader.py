"""Nonblocking reader for the board's dedicated diagnostic UART."""
from queue import Empty, Queue
import threading


class PipelineLogReader:
    def __init__(self, port, baudrate=921600, serial_factory=None):
        self.port = str(port)
        self.baudrate = int(baudrate)
        self.serial_factory = serial_factory
        self.lines = Queue()
        self.error = None
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            raise RuntimeError('pipeline log reader is already running')
        self.lines = Queue()
        self.error = None
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name='pipeline-log-reader', daemon=True)
        self._thread.start()

    def _open_serial(self):
        factory = self.serial_factory
        if factory is None:
            import serial
            port = serial.Serial()
            port.port = self.port
            port.baudrate = self.baudrate
            port.timeout = .1
            port.write_timeout = .1
            port.dtr = False
            port.rts = False
            port.open()
            return port
        return factory(port=self.port, baudrate=self.baudrate, timeout=.1,
                       write_timeout=.1, dsrdtr=False, rtscts=False)

    def _run(self):
        serial_port = None
        pending = bytearray()
        try:
            serial_port = self._open_serial()
            while not self._stop.is_set():
                chunk = serial_port.read(4096)
                if not chunk:
                    continue
                pending.extend(chunk)
                while True:
                    newline = pending.find(b'\n')
                    if newline < 0:
                        break
                    raw = bytes(pending[:newline]).rstrip(b'\r')
                    del pending[:newline + 1]
                    self.lines.put(raw.decode('utf-8', errors='replace'))
            if pending:
                self.lines.put(bytes(pending).rstrip(b'\r').decode('utf-8', errors='replace'))
        except Exception as exc:
            if not self._stop.is_set():
                self.error = exc
        finally:
            if serial_port is not None:
                try:
                    serial_port.close()
                except Exception as exc:
                    if self.error is None and not self._stop.is_set():
                        self.error = exc

    def read_lines(self, limit=256):
        result = []
        for _ in range(max(0, int(limit))):
            try:
                result.append(self.lines.get_nowait())
            except Empty:
                break
        return result

    def join(self, timeout=None):
        if self._thread is not None:
            self._thread.join(timeout)

    def stop(self, timeout=1.0):
        self._stop.set()
        self.join(timeout)
        return self.error
