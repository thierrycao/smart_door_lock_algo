import queue
import struct
import sys
import time
import types
import unittest
from unittest.mock import patch
from tools.face_detect import protocol as p
from tools.face_detect.client import Client


class Serial:
    def __init__(self, *args, **kwargs):
        self.rx = queue.Queue()
        self.dtr = False
        self.closed = False

    def write(self, wire):
        command = p.Decoder().feed(wire)[0]
        data = struct.pack('<7I', p.VERSION, 6, 320, 240, 50, 320, 240) if command.message_id == p.HELLO else b''
        status = 3 if command.message_id == p.SET_CONFIG else 0
        response = p.encode(command.message_id, command.sequence,
                            struct.pack('<HH', status, 0) + data, 1 | (4 if status else 0))
        # Exercise transport fragmentation, not just codec calls.
        self.rx.put(response[:7])
        self.rx.put(response[7:])
        return len(wire)

    def read(self, size):
        try:
            return self.rx.get(timeout=.02)
        except queue.Empty:
            return b''

    def cancel_read(self):
        self.rx.put(b'')

    def close(self):
        self.closed = True


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.patch = patch.dict(sys.modules, serial=types.SimpleNamespace(Serial=Serial))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.client = Client('mock')

    def tearDown(self):
        self.client.close()
        self.patch.stop()

    def test_handshake_response_error_and_close(self):
        self.assertEqual(self.client.capabilities, 6)
        self.assertEqual(self.client.command(p.START), b'')
        with self.assertRaisesRegex(RuntimeError, p.ERRORS[3]):
            self.client.command(p.SET_CONFIG, p.checked_config(p.DEFAULTS))
        self.client.close()
        self.assertFalse(self.client.reader.is_alive())
        self.assertTrue(self.client.port.closed)

    def test_preview_overflow_preserves_registration(self):
        frames = [p.encode(p.REGISTRATION, 42, struct.pack('<5I', 1, 0, 1, 1, 5), 2)]
        frames += [p.encode(p.PREVIEW_IMAGE, 0, bytes(80), 2) for _ in range(80)]
        self.client.port.rx.put(b''.join(frames))
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            with self.client.cv:
                if len(self.client.events) == 64:
                    break
            time.sleep(.005)
        events = self.client.poll()
        self.assertEqual(len(events), 64)
        self.assertEqual(events[0].message_id, p.REGISTRATION)
        self.assertIsNone(self.client.error)

class ConnectionFailureTests(unittest.TestCase):
    def test_silent_port_times_out_and_is_closed(self):
        port = Serial()
        port.write = lambda wire: len(wire)
        with patch.dict(sys.modules, serial=types.SimpleNamespace(Serial=lambda *a, **k: port)):
            start = time.monotonic()
            with self.assertRaisesRegex(TimeoutError, '握手超时'):
                Client('silent', handshake_timeout=.05)
            self.assertLess(time.monotonic() - start, .5)
        self.assertTrue(port.closed)

    def test_connection_can_be_cancelled_during_handshake(self):
        import threading
        port = Serial()
        port.write = lambda wire: len(wire)
        cancel = threading.Event()
        timer = threading.Timer(.05, cancel.set)
        with patch.dict(sys.modules, serial=types.SimpleNamespace(Serial=lambda *a, **k: port)):
            timer.start()
            try:
                start = time.monotonic()
                with self.assertRaisesRegex(InterruptedError, '已取消连接'):
                    Client('silent', cancel_event=cancel)
                self.assertLess(time.monotonic() - start, .5)
            finally:
                timer.join()
        self.assertTrue(port.closed)
