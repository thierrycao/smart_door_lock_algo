import unittest
from tools.face_detect import protocol as p
from tools.face_detect.cup2_gui.workflow import Workflow, Policy


def result(frame, **changes):
    r=p.parse_result(bytes(152))
    r.update(session=1, frame=frame, track_id=1, target_active=1, feature_valid=1,
             is_live=1, live_score_count=5, id=7, matched=1)
    r.update(changes)
    return r


class WorkflowTests(unittest.TestCase):
    def test_two_cumulative_matches_same_target(self):
        f=Workflow('recognize')
        self.assertIsNone(f.consume(result(1)))
        self.assertIsNone(f.consume(result(2, feature_valid=0)))
        self.assertEqual(f.consume(result(3)), 'recognized')

    def test_different_ids_cannot_combine(self):
        f=Workflow('recognize')
        self.assertIsNone(f.consume(result(1, id=2)))
        self.assertIsNone(f.consume(result(2, id=3)))
        self.assertEqual(f.consume(result(3, id=2)), 'recognized')

    def test_target_switch_clears_confirmation(self):
        f=Workflow('recognize')
        f.consume(result(1))
        self.assertIsNone(f.consume(result(2,track_id=2)))
        self.assertEqual(f.confirm_cnt,1)

    def test_fake_full_windows_and_unknown_frames(self):
        f=Workflow('recognize')
        for i in range(1,11):
            f.consume(result(i, feature_valid=0, is_live=0, live_filterd=1,
                             live_score_count=0 if i <= 2 else 5))
            if i < 10: self.assertNotIn('fake', f.events)
        self.assertIn('fake', f.events)
        self.assertEqual(f.fake_cnt,0)
        for i in range(11,21): f.consume(result(i,feature_valid=0,det_lost_cnt=1))
        self.assertNotIn('fake',f.events)

    def test_frame_30_success_wins_and_frame_31_never_counts(self):
        f=Workflow('recognize')
        for i in range(1,29): f.consume(result(i,matched=0))
        f.consume(result(29))
        self.assertEqual(f.consume(result(30)), 'recognized')
        f.consume(result(31))
        self.assertEqual(f.frame_cnt,30)

    def test_timeout_at_exactly_30_and_duplicate_ignored(self):
        f=Workflow('recognize')
        for i in range(1,31):
            r=result(i,matched=0)
            f.consume(r); f.consume(r)
        self.assertEqual((f.frame_cnt,f.outcome),(30,'timeout'))

    def test_registration_all_four_poses_requires_live_feature(self):
        f=Workflow('register')
        f.consume(result(1,pitch=20,feature_valid=0))
        self.assertEqual(f.stage,0)
        for i,pose in enumerate([dict(pitch=20),dict(yaw=20),dict(pitch=-20),dict(yaw=-20)],2):
            f.consume(result(i,**pose))
        self.assertEqual(f.outcome,'commit')

    def test_registration_track_loss_resets_stages_not_total(self):
        f=Workflow('register')
        f.consume(result(1,pitch=20))
        f.consume(result(2,target_active=0))
        self.assertEqual((f.stage,f.frame_cnt,f.pose_frame_cnt),(0,2,0))

    def test_invalid_policy(self):
        for values in [dict(fake_frames=11),dict(confirm_frames=31),dict(max_frames=0),dict(pose_degrees=float('nan'))]:
            with self.assertRaises(ValueError): Policy(**values)

    def test_camera_direction_calibration(self):
        for sign in (-1,1):
            f=Workflow('register',Policy(up_sign=sign,left_sign=sign))
            for i,pose in enumerate([dict(pitch=20*sign),dict(yaw=20*sign),dict(pitch=-20*sign),dict(yaw=-20*sign)],1):
                f.consume(result(i,**pose))
            self.assertEqual(f.outcome,'commit')
