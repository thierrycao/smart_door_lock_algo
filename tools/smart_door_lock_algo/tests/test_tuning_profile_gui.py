import struct
import unittest
from tools.smart_door_lock_algo import protocol as p

class TuningProfileGuiTests(unittest.TestCase):
    def test_profile_widgets_and_actions_exist(self):
        from pathlib import Path
        source = Path('tools/smart_door_lock_algo/gui.py').read_text(encoding='utf-8')
        for token in ('read_tuning_profile', 'apply_tuning_profile', 'reset_tuning_profile'):
            self.assertIn(token, source)
        self.assertIn('tuning_profile_values', source)

    def test_profile_commands_use_capability_gate(self):
        self.assertEqual(p.CAP_TUNING_PROFILE, 1 << 25)
        self.assertEqual(p.decode_tuning_profile(p.encode_tuning_profile(p.DEFAULT_TUNING_PROFILE)),
                         p.DEFAULT_TUNING_PROFILE)

if __name__ == '__main__':
    unittest.main()
