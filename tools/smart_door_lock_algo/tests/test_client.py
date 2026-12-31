"""Exercise the real reader against serial-sized reads, including short tails."""
import collections
import struct
import sys
import threading
import time
import types
import unittest
from unittest.mock import patch

from tools.smart_door_lock_algo.client import Client
from tools.smart_door_lock_algo import protocol as p


class Serial:
    def __init__(self):
        self.cv = threading.Condition()
        self.rx = bytearray()
        self.closed = self.cancelled = False
        self.timeout = .05
        self.oversized_reads = 0
        self.read_calls = 0
        self.commands = []
        self.command_responses = {}
        self.dropped_commands = set()
        self.hello_body = struct.pack('<7I', p.VERSION, 127, 640, 480, 50, 640, 480)

    def open(self):
        pass

    @property
    def in_waiting(self):
        with self.cv:
            return len(self.rx)

    def feed(self, data):
        with self.cv:
            self.rx.extend(data)
            self.cv.notify_all()

    def read(self, size):
        deadline = time.monotonic() + self.timeout
        with self.cv:
            self.read_calls += 1
            self.oversized_reads += size > max(1, len(self.rx))
            while len(self.rx) < size and not self.cancelled:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.cv.wait(remaining)
            data = bytes(self.rx[:size])
            del self.rx[:size]
            return data

    def write(self, wire):
        frame = p.Decoder().feed(wire)[0]
        self.commands.append((frame.message_id, frame.payload))
        if frame.message_id in self.dropped_commands:
            return len(wire)
        body = self.hello_body if frame.message_id == p.HELLO else b''
        if frame.message_id == p.ALGORITHM_VERSIONS:
            body = self.algorithm_versions
        status, body = self.command_responses.get(frame.message_id, (0, body))
        self.feed(p.encode(frame.message_id, frame.sequence, struct.pack('<HH', status, 0) + body, 1))
        return len(wire)

    def cancel_read(self):
        with self.cv:
            self.cancelled = True
            self.cv.notify_all()

    def close(self):
        self.closed = True


class ClientTests(unittest.TestCase):
    def connect_with_capabilities(self, capabilities, *, responses=None, dropped=(), timeout=3):
        self.client.close()
        self.port = Serial()
        self.port.hello_body = struct.pack('<7I', p.VERSION, capabilities, 640, 480, 50, 640, 480)
        self.port.command_responses.update(responses or {})
        self.port.dropped_commands.update(dropped)
        self.client = Client('mock', timeout=timeout)
        self.addCleanup(self.client.close)
        return self.client

    def test_detail_negotiation_is_capability_gated_once(self):
        for capabilities, expected in (
                (0, []),
                (p.CAP_PALM, []),
                (p.CAP_PALM_DETAILS, []),
                (p.CAP_PALM | p.CAP_PALM_DETAILS, [p.PALM_DETAILS]),
                (p.CAP_FACE_DETAILS, [p.SET_FACE_DETAILS]),
                (p.CAP_PALM | p.CAP_PALM_DETAILS | p.CAP_FACE_DETAILS,
                 [p.PALM_DETAILS, p.SET_FACE_DETAILS])):
            with self.subTest(capabilities=capabilities):
                client = self.connect_with_capabilities(capabilities)
                requests = [(mid, data) for mid, data in self.port.commands if mid != p.HELLO]
                self.assertEqual(requests, [(mid, struct.pack('<I', 1)) for mid in expected])
                self.assertEqual(client.face_details_enabled, bool(capabilities & p.CAP_FACE_DETAILS))
                self.assertIsNone(client.face_details_error)

    def test_bio_both_command_requires_explicit_capability(self):
        payload = p.BusinessPolicy().encode_both()
        client = self.connect_with_capabilities(p.CAP_PALM)
        before = list(self.port.commands)
        with self.assertRaisesRegex(RuntimeError, '双路识别'):
            client.command(p.CMD_BIO_BEGIN_BOTH, payload)
        self.assertEqual(self.port.commands, before)
        client = self.connect_with_capabilities(p.CAP_PALM | p.CAP_BIO_BOTH)
        self.assertEqual(client.command(p.CMD_BIO_BEGIN_BOTH, payload), b'')

    def test_failed_face_details_enable_keeps_legacy_connection(self):
        for dropped in (False, True):
            with self.subTest(timeout=dropped):
                client = self.connect_with_capabilities(p.CAP_FACE_DETAILS,
                    responses={p.SET_FACE_DETAILS: (p.STATUS_UNSUPPORTED, b'')},
                    dropped=(p.SET_FACE_DETAILS,) if dropped else (), timeout=.05)
                self.assertFalse(client.face_details_enabled)
                self.assertTrue(client.face_details_error)
                self.assertEqual(client.command(p.STATUS), b'')
                self.assertFalse(self.port.closed)
                self.assertEqual([mid for mid, _ in self.port.commands].count(p.SET_FACE_DETAILS), 1)

    def test_nonempty_face_details_response_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'face details response'):
            self.connect_with_capabilities(p.CAP_FACE_DETAILS,
                responses={p.SET_FACE_DETAILS: (0, bytes(4))})
        self.assertTrue(self.port.closed)

    def test_face_only_connection_accepts_blank_palm_version(self):
        self.client.close()
        self.port = Serial()
        self.port.hello_body = struct.pack('<7I', p.VERSION, p.CAP_ALGORITHM_VERSIONS,
                                           640, 480, 50, 640, 480)
        self.port.algorithm_versions = struct.pack('64s64s', b'face.test.moss', b'')
        self.client = Client('mock')
        self.addCleanup(self.client.close)
        self.assertEqual((self.client.face_algorithm_version, self.client.palm_algorithm_version),
                         ('face.test.moss', ''))

    def test_face_only_client_blocks_palm_traffic_but_keeps_face_registry(self):
        client = self.connect_with_capabilities(0)
        before = list(self.port.commands)
        requests = [(mid, b'') for mid in (p.PALM_START, p.PALM_STOP, p.GET_PALM_CONFIG,
                    p.SET_PALM_CONFIG, p.PALM_DETAILS, p.PALM_REGISTRY_DETAILS,
                    p.GET_PALM_AREA, p.SET_PALM_AREA)]
        requests += [(mid, struct.pack('<2I', algorithm, 0))
                     for mid in (p.BIO_BEGIN, p.BIO_REGISTRY, p.BIO_DELETE)
                     for algorithm in (p.ALGO_PALM, p.ALGO_BOTH)]
        for mid, payload in requests:
            with self.subTest(mid=mid, payload=payload), self.assertRaisesRegex(RuntimeError, '不支持掌静脉'):
                client.command(mid, payload)
        self.assertEqual(self.port.commands, before)
        for mid in (p.BIO_REGISTRY, p.BIO_DELETE):
            payload = struct.pack('<2I', p.ALGO_FACE, 0)
            client.command(mid, payload)
            self.assertEqual(self.port.commands[-1], (mid, payload))

    def test_hello_versions_and_legacy_connection(self):
        self.assertIsNone(self.client.face_algorithm_version)
        self.assertIsNone(self.client.palm_algorithm_version)
        self.client.close()
        self.port = Serial()
        face = 'lsface.venusa.0.0.0007.261204.moss'
        palm = 'lspalm.venusa.0.0.0003.0.261207_moss'
        self.port.hello_body = struct.pack('<7I', p.VERSION,
            p.CAP_ALGORITHM_VERSIONS, 640, 480, 50, 640, 480)
        self.port.algorithm_versions = struct.pack('64s64s', face.encode(), palm.encode())
        client = Client('mock')
        self.addCleanup(client.close)
        self.assertEqual((client.face_algorithm_version, client.palm_algorithm_version), (face, palm))

    def setUp(self):
        self.port = Serial()
        self.patch = patch.dict(sys.modules, serial=types.SimpleNamespace(Serial=lambda: self.port))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.client = Client('mock')
        self.addCleanup(self.client.close)

    def wait(self, predicate):
        deadline = time.monotonic() + 2
        while not predicate():
            if time.monotonic() > deadline:
                self.fail('reader did not deliver data')
            time.sleep(.001)

    def test_short_responses_do_not_wait_to_fill_a_large_read(self):
        self.client.command(p.STATUS)
        self.assertEqual(self.port.oversized_reads, 0)

    def test_fragmented_full_image_tail_and_coalesced_result(self):
        pixels = bytes(range(256)) * 1200
        payload = struct.pack('<5I', 1, 1, 0, 640, 480) + pixels
        wire = p.encode(0x202, 0, payload, 2) + p.encode(p.FACE_RESULT, 0, b'result', 2)
        for begin in range(0, len(wire), 997):
            self.port.feed(wire[begin:begin+997])
        self.wait(lambda: len(self.client.events) == 2)
        events = self.client.poll()
        self.assertEqual(events[0].payload, payload)
        self.assertEqual(events[1].payload, b'result')
        self.assertEqual(self.port.oversized_reads, 0)

    def test_idle_read_remains_blocking_and_close_cancels_it(self):
        before = self.port.read_calls
        time.sleep(.12)
        self.assertLess(self.port.read_calls - before, 8)
        self.client.close()
        self.assertFalse(self.client.reader.is_alive())
        self.assertTrue(self.port.closed)

    def test_activity_is_coalesced_until_poll_and_can_be_detached(self):
        notifications = []
        self.client.set_activity_callback(lambda: notifications.append(threading.get_ident()))
        event = p.encode(p.FRAME_STATUS, 0, b'status', 2)
        self.port.feed(event + event)
        self.wait(lambda: len(self.client.events) == 2 and notifications)
        self.assertEqual(len(notifications), 1)
        self.assertNotEqual(notifications[0], threading.get_ident())
        self.assertEqual(len(self.client.poll()), 2)
        self.port.feed(event)
        self.wait(lambda: len(notifications) == 2)
        self.client.poll()
        self.client.set_activity_callback(None)
        self.port.feed(event)
        self.wait(lambda: len(self.client.events) == 1)
        self.assertEqual(len(notifications), 2)
        self.client.set_activity_callback(lambda: notifications.append(threading.get_ident()))
        self.assertEqual(len(notifications), 3)  # Attaching must not lose already queued data.

    def test_reader_error_wakes_consumer(self):
        notified = threading.Event()
        self.client.set_activity_callback(notified.set)
        with self.client.cv:
            self.client.events = collections.deque(maxlen=1)
        self.port.feed(p.encode(p.FRAME_STATUS, 0, b'a', 2) + p.encode(p.FRAME_STATUS, 0, b'b', 2))
        self.assertTrue(notified.wait(2))
        with self.assertRaisesRegex(OSError, 'overflow'):
            self.client.poll()
