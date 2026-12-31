"""The low-level touch op: five actions, both platforms, no phone.

`input.touch` is what the slider and the hold-until-done modules stand on:
DOWN, MOVE and UP as separate events, and a whole path batched where the
transport can (adb) or driven one event at a time where it cannot (iPhone
Mirroring, where each event is a synthesized mouse record).
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from phone_harness.transport import Unsupported  # noqa: E402

try:
    from phone_harness import ios as ios_mod
except ImportError:                      # no pyobjc here: stub the frameworks,
    import importlib.machinery           # as test_ios_session does
    import types

    class _LazyModule(types.ModuleType):
        def __getattr__(self, name):
            if name.startswith("__"):
                raise AttributeError(name)
            obj = type(name, (), {})
            setattr(self, name, obj)
            return obj

    for _name in ("Quartz", "Vision", "Foundation", "AppKit",
                  "ApplicationServices", "objc", "CoreFoundation"):
        if _name in sys.modules:
            continue
        _mod = _LazyModule(_name)
        _mod.__spec__ = importlib.machinery.ModuleSpec(_name, loader=None)
        sys.modules[_name] = _mod
    from phone_harness import ios as ios_mod

try:
    from tests.test_android import Recorded
except ImportError:                                    # run as a script
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_android import Recorded


class AndroidLowLevelTouch(unittest.TestCase):
    def test_one_event_is_one_motionevent(self):
        p = Recorded()
        p._input_touch("down", 100, 200)
        p._input_touch("move", 120, 201)
        p._input_touch("up", 120, 201)
        self.assertEqual(p.sent, ["input motionevent DOWN 100 200",
                                  "input motionevent MOVE 120 201",
                                  "input motionevent UP 120 201"])

    def test_a_path_batches_into_one_shell_call(self):
        p = Recorded()
        p._input_touch("path", path=[(10, 20, 0), (60, 21, 0.02), (120, 20, 0.02)], hold=0.15)
        self.assertEqual(len(p.sent), 1)
        cmd = p.sent[0]
        self.assertIn("input motionevent DOWN 10 20", cmd)
        self.assertIn("input motionevent MOVE 60 21", cmd)
        self.assertIn("input motionevent MOVE 120 20", cmd)
        self.assertIn("sleep 0.15", cmd)
        self.assertTrue(cmd.rstrip().endswith("input motionevent UP 120 20"))

    def test_old_android_falls_back_to_one_swipe(self):
        p = Recorded(fail_motionevent=True)
        res = p._input_touch("path", path=[(10, 20, 0), (200, 20, 0.2)], hold=0.1)
        self.assertEqual(res, {"fallback": "swipe"})
        self.assertTrue(any(c.startswith("input swipe 10 20 200 20") for c in p.sent))

    def test_a_lone_move_on_old_android_is_refused(self):
        p = Recorded(fail_motionevent=True)
        p._motionevents = False
        with self.assertRaises(Unsupported):
            p._input_touch("down", 10, 20)

    def test_bad_action_and_missing_coords_are_errors(self):
        p = Recorded()
        with self.assertRaises(ValueError):
            p._input_touch("tap", 1, 2)
        with self.assertRaises(ValueError):
            p._input_touch("down")


class MirrorLowLevelTouch(unittest.TestCase):
    """Quartz is a Mac module; the mirror is exercised with a recording stub."""

    def setUp(self):
        import unittest.mock as mock
        self.events = []
        self.mirror = mock.MagicMock()
        self.mirror.touch.side_effect = lambda a, x, y: self.events.append((a, x, y))
        self.ios = mock.MagicMock()
        self.ios.mirror = self.mirror

    def test_a_path_goes_to_the_transport_in_one_piece(self):
        # Both transports (mirror and background) own the whole gesture in
        # touch_path: focus once, DOWN, Dragged per point, hold, UP.
        path = [(1, 2, 0), (3, 4, 0.01), (5, 6, 0.01)]
        res = ios_mod.IPhone._input_touch(self.ios, "path", path=path, hold=0.05)
        self.mirror.touch_path.assert_called_once_with(path, hold=0.05)
        self.assertEqual(res["events"], 4)

    def test_a_transport_without_touch_path_drags_instead(self):
        self.mirror.touch_path = None
        res = ios_mod.IPhone._input_touch(self.ios, "path",
                                          path=[(1, 2, 0), (30, 2, 0.1)], hold=0.0)
        self.mirror.drag.assert_called_once()
        args, kw = self.mirror.drag.call_args
        self.assertEqual(args, (1, 2, 30, 2))
        self.assertEqual(kw["steps"], 1)
        self.assertEqual(res["events"], 2)

    def test_single_events_pass_straight_through(self):
        ios_mod.IPhone._input_touch(self.ios, "down", 10, 20)
        ios_mod.IPhone._input_touch(self.ios, "up", 10, 20)
        self.assertEqual(self.events, [("down", 10, 20), ("up", 10, 20)])

    def test_an_empty_path_is_refused(self):
        with self.assertRaises(ValueError):
            ios_mod.IPhone._input_touch(self.ios, "path", path=[])


if __name__ == "__main__":
    unittest.main()
