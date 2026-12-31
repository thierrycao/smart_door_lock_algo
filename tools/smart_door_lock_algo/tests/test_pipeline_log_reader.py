import time
import unittest

from tools.smart_door_lock_algo.pipeline_log_reader import PipelineLogReader


class FakeSerial:
    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.closed = False

    def read(self, _size):
        if self.chunks:
            return self.chunks.pop(0)
        time.sleep(.005)
        return b''

    def close(self):
        self.closed = True


class PipelineLogReaderTests(unittest.TestCase):
    def test_reads_complete_lines_across_partial_serial_chunks(self):
        serial = FakeSerial([b'[PIPE] cp session=1 ', b'frame=2 total_us=3\r\nordinary\n'])
        reader = PipelineLogReader('fake-uart', serial_factory=lambda **_kwargs: serial)
        reader.start()
        deadline = time.monotonic() + 1
        lines = []
        while time.monotonic() < deadline and len(lines) < 2:
            lines.extend(reader.read_lines())
            time.sleep(.005)
        reader.stop()
        self.assertEqual(lines, ['[PIPE] cp session=1 frame=2 total_us=3', 'ordinary'])
        self.assertTrue(serial.closed)
        self.assertIsNone(reader.error)

    def test_reports_serial_open_failure_and_stops_cleanly(self):
        def fail_open(**_kwargs):
            raise OSError('port busy')
        reader = PipelineLogReader('busy-uart', serial_factory=fail_open)
        reader.start()
        reader.join(1)
        self.assertIsInstance(reader.error, OSError)
        self.assertIn('port busy', str(reader.error))
        reader.stop()


if __name__ == '__main__':
    unittest.main()
