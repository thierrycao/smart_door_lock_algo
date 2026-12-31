"""Deterministic host business policy; no Qt, device or filesystem dependency."""
from dataclasses import dataclass, asdict
import math


@dataclass(frozen=True)
class Policy:
    max_frames: int = 30
    fake_frames: int = 8
    window_frames: int = 10
    confirm_frames: int = 2
    pose_degrees: float = 15.0
    up_sign: int = 1
    left_sign: int = 1

    def __post_init__(self):
        if not (1 <= self.max_frames <= 10000 and 1 <= self.fake_frames <= self.window_frames <= 10000
                and 1 <= self.confirm_frames <= self.max_frames
                and math.isfinite(self.pose_degrees) and 0 < self.pose_degrees < 30
                and self.up_sign in (-1,1) and self.left_sign in (-1,1)):
            raise ValueError('业务阈值无效：确认次数不得超过总帧数，假体帧数不得超过窗口')


class Workflow:
    poses = ('up', 'left', 'down', 'right')

    def __init__(self, mode, policy=None, live_threshold=.8):
        if mode not in ('register', 'recognize'):
            raise ValueError('invalid business mode')
        self.mode, self.policy = mode, policy or Policy()
        self.live_threshold = live_threshold
        # frame_cnt remains the total number of frames for compatibility with
        # existing recordings. pose_frame_cnt is the independent budget used
        # by each registration angle (and by the timeout check).
        self.frame_cnt = self.track_cnt = self.fake_cnt = self.confirm_cnt = 0
        self.pose_frame_cnt = 0
        self.track_id = self.stage = 0
        self.hits = {}
        self.last_key = None
        self.outcome = None
        self.events = []

    def snapshot(self):
        return dict(mode=self.mode, policy=asdict(self.policy), frame_cnt=self.frame_cnt,
                    pose_frame_cnt=self.pose_frame_cnt,
                    track_cnt=self.track_cnt, fake_cnt=self.fake_cnt, confirm_cnt=self.confirm_cnt,
                    track_id=self.track_id, stage=self.stage, outcome=self.outcome)

    def consume(self, r):
        self.events = []
        key = (r['session'], r['frame'])
        if self.outcome or (self.last_key is not None and key <= self.last_key):
            return self.outcome
        self.last_key = key
        self.frame_cnt += 1
        self.pose_frame_cnt += 1
        track = r['track_id'] if r['target_active'] else 0
        if track != self.track_id:
            self.track_id = track
            self.track_cnt = self.fake_cnt = self.confirm_cnt = self.stage = 0
            self.pose_frame_cnt = 0
            self.hits.clear()
            self.events.append('target_changed')
        if track > 0:
            self.track_cnt += 1
            # Warmup, lost targets and skipped quality stages are unknown, not fake.
            evaluated = (r['live_score_count'] > 0 and not r['det_lost_cnt'] and
                         not any(r[f] for f in ('face_too_small','confidence_filtered','head_pose_filtered','eyes_filtered')))
            if evaluated and r['live_filterd'] and not r['is_live'] and r['live_last_score'] < self.live_threshold:
                self.fake_cnt += 1
            if self.track_cnt % self.policy.window_frames == 0:
                if self.fake_cnt >= self.policy.fake_frames:
                    self.events.append('fake')
                self.fake_cnt = 0
            usable = r['feature_valid'] and r['is_live'] and not r['det_lost_cnt']
            if usable and self.mode == 'recognize' and r['matched'] and r['id']:
                self.hits[r['id']] = self.hits.get(r['id'], 0) + 1
                self.confirm_cnt = self.hits[r['id']]
                if self.confirm_cnt >= self.policy.confirm_frames:
                    self.outcome = 'recognized'
            if usable and self.mode == 'register':
                # Engine angles are input-image coordinates; signs are explicitly
                # displayed/configured by the UI, never inferred from mirrored pixels.
                angles = (self.policy.up_sign * r['pitch'], self.policy.left_sign * r['yaw'],
                          -self.policy.up_sign * r['pitch'], -self.policy.left_sign * r['yaw'])
                if angles[self.stage] >= self.policy.pose_degrees:
                    self.stage += 1
                    self.events.append('stage_complete')
                    if self.stage == len(self.poses):
                        self.outcome = 'commit'
                    else:
                        self.pose_frame_cnt = 0
        # A successful frame wins over timeout. Registration checks the
        # current pose's budget; recognition uses the run's total budget.
        frame_budget = self.pose_frame_cnt if self.mode == 'register' else self.frame_cnt
        if self.outcome is None and frame_budget >= self.policy.max_frames:
            self.outcome = 'timeout'
        return self.outcome
