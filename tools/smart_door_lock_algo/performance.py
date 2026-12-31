"""Parsing and bounded correlation of device-side biometric PIPE timing logs."""
from collections import OrderedDict, deque
import re

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_PIPE = re.compile(r"\[PIPE\]\s+(\w+)\s+(.*)$")
_FIELD = re.compile(r"([A-Za-z_]\w*)=(-?\d+|[^\s]+)")
_SUPPORTED = frozenset(('cp', 'ap', 'usb', 'tuning', 'bio_begin', 'bio_frame', 'bio_end'))


def _value(raw):
    try:
        return int(raw, 10)
    except (TypeError, ValueError):
        return raw


def parse_pipeline_line(line):
    """Return one normalized PIPE record, or None for unrelated/broken lines."""
    match = _PIPE.search(_ANSI.sub('', str(line)))
    if not match:
        return None
    stage, raw_fields = match.groups()
    if stage not in _SUPPORTED:
        return None
    fields = {key: _value(value) for key, value in _FIELD.findall(raw_fields)}
    if stage == 'bio_end' and not fields:
        values = raw_fields.split()
        if len(values) == 5 and all(re.fullmatch(r"-?\d+", value) for value in values):
            session, request, face_outcome, palm_outcome, error = map(int, values)
            fields = dict(session=session, request=request, face_outcome=face_outcome,
                          palm_outcome=palm_outcome, error=error)
    if not fields:
        return None
    return dict(stage=stage, **fields)


def host_frame_timing(request_at, first_event_at, ready_at, gui_started_at):
    """Measure host-local frame boundaries without inventing request time."""
    timing = {
        'request_kind': 'next_frame' if request_at is not None else 'self_paced_or_unsolicited',
        'gui_ms': max(0.0, ready_at - gui_started_at) * 1000.0,
    }
    if request_at is not None:
        timing['request_to_ready_ms'] = max(0.0, ready_at - request_at) * 1000.0
    if first_event_at is not None:
        timing['first_event_to_ready_ms'] = max(0.0, ready_at - first_event_at) * 1000.0
    return timing


class PipelineTimingStore:
    """Keep bounded raw records, per-frame stage data and business boundaries."""

    def __init__(self, max_frames=512, max_business=128, max_records=4096):
        self.max_frames = max(1, int(max_frames))
        self.max_business = max(1, int(max_business))
        self.records = deque(maxlen=max(1, int(max_records)))
        self._frames = OrderedDict()
        self._business = OrderedDict()
        self._active_session = None

    def clear(self):
        self.records.clear()
        self._frames.clear()
        self._business.clear()
        self._active_session = None

    def _frame(self, session, frame):
        key = (session, frame)
        row = self._frames.get(key)
        if row is None:
            row = dict(session=session, frame=frame)
            self._frames[key] = row
            while len(self._frames) > self.max_frames:
                self._frames.popitem(last=False)
        else:
            self._frames.move_to_end(key)
        return row

    def _business_row(self, session, request):
        key = (session, request)
        row = self._business.get(key)
        if row is None:
            row = dict(session=session, request=request, frames=[])
            self._business[key] = row
            while len(self._business) > self.max_business:
                self._business.popitem(last=False)
        else:
            self._business.move_to_end(key)
        return row

    def ingest(self, line, received_at=None):
        record = parse_pipeline_line(line)
        if record is None:
            return None
        record['received_at'] = received_at
        self.records.append(record)
        stage = record['stage']

        if stage == 'bio_begin':
            session = record.get('session')
            request = record.get('request')
            if session is not None:
                self._active_session = session
                if request is not None:
                    self._business_row(session, request)['begin'] = record
        elif stage in ('cp', 'usb', 'tuning'):
            session, frame = record.get('session'), record.get('frame')
            if session is not None and frame is not None:
                self._frame(session, frame)[stage] = record
        elif stage == 'ap':
            frame = record.get('frame')
            if frame is not None and self._active_session is not None:
                self._frame(self._active_session, frame)['ap'] = record
        elif stage == 'bio_frame':
            session, request = record.get('session'), record.get('request')
            frame = record.get('frame')
            if session is not None:
                self._active_session = session
                if frame is not None:
                    self._frame(session, frame)['bio'] = record
                if request is not None:
                    row = self._business_row(session, request)
                    row['frames'].append(record)
        elif stage == 'bio_end':
            session, request = record.get('session'), record.get('request')
            if session is not None and request is not None:
                self._business_row(session, request)['end'] = record
        return record

    def frame_rows(self, limit=None):
        rows = list(self._frames.values())
        return rows[-max(0, int(limit)):] if limit is not None else rows

    def business_rows(self, limit=None):
        rows = list(self._business.values())
        return rows[-max(0, int(limit)):] if limit is not None else rows
