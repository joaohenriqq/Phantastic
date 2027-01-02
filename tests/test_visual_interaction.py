"""The slider and the hold-until-done gestures, on still images and a fake phone.

No device is touched: a ToyDriver hands out canned frames and records the
touch events, so what is asserted here is the arithmetic and the gesture
shape, which are the parts that broke silently before.
"""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_harness import reactive_long_press as hold  # noqa: E402
from phone_harness import visual_slider_align as slider  # noqa: E402
from phone_harness.driver import Driver, Frame  # noqa: E402

try:
    import cv2
    HAVE_CV = True
except Exception:                                   # pragma: no cover
    HAVE_CV = False


def notch_scene(target_x=300, target_y=120, size=60, width=420, height=300, seed=5):
    """A background with a darkened notch and the piece cut from it.

    Same construction as a real slider captcha: the notch is the piece's
    shadow, the piece keeps its alpha mask."""
    r = np.random.default_rng(seed)
    bg = r.integers(40, 220, size=(height, width, 3), dtype=np.uint8)
    for _ in range(40):
        c = tuple(int(v) for v in r.integers(0, 255, 3))
        cv2.line(bg, (int(r.integers(0, width)), int(r.integers(0, height))),
                 (int(r.integers(0, width)), int(r.integers(0, height))), c, 2)
    bg = cv2.GaussianBlur(bg, (3, 3), 0)
    mask = np.zeros((size, size), np.uint8)
    cv2.circle(mask, (size // 2, size // 2), size // 2 - 4, 255, -1)
    piece = cv2.cvtColor(bg[target_y:target_y + size, target_x:target_x + size],
                         cv2.COLOR_BGR2BGRA)
    piece[:, :, 3] = mask
    hole = bg.copy()
    region = hole[target_y:target_y + size, target_x:target_x + size]
    inside = mask > 0
    region[inside] = (region[inside].astype(np.int16) // 3).astype(np.uint8)
    cv2.circle(hole, (target_x + size // 2, target_y + size // 2),
               size // 2 - 4, (255, 255, 255), 2)
    return piece, hole



def slider_scene(piece_x=40, piece_y=120, target_x=300, target_y=120,
                 width=420, height=300):
    """One screenshot of a slider captcha: the notch in the background and the
    piece already sitting somewhere else on it, as the phone shows it."""
    piece, hole = notch_scene(target_x, target_y, width=width, height=height)
    screen = hole.copy()
    h, w = piece.shape[:2]
    inside = piece[:, :, 3] > 0
    roi = screen[piece_y:piece_y + h, piece_x:piece_x + w]
    roi[inside] = piece[:, :, :3][inside]
    return screen, {"x": piece_x, "y": piece_y, "w": w, "h": h}


class ToyDriver(Driver):
    """A phone that never moves: frames come from `frames`, touches are kept."""

    name = "toy"

    def __init__(self, frames, bounds=(0, 0, 420, 300)):
        self.frames = list(frames)
        self._last = self.frames[-1]
        self.b = {"x": bounds[0], "y": bounds[1], "w": bounds[2], "h": bounds[3]}
        self.events = []
        self.paths = []

    def grab(self):
        if len(self.frames) > 1:
            self._last = self.frames.pop(0)
        return Frame(self._last, self.b)

    def bounds(self):
        return self.b

    def touch(self, action, x, y):
        self.events.append((action, round(x, 2), round(y, 2)))

    def touch_path(self, path, hold=0.0):
        self.paths.append((list(path), hold))
        self.events.append(("down", round(path[0][0], 2), round(path[0][1], 2)))
        for x, y, _ in path[1:]:
            self.events.append(("move", round(x, 2), round(y, 2)))
        self.events.append(("up", round(path[-1][0], 2), round(path[-1][1], 2)))


@unittest.skipUnless(HAVE_CV, "OpenCV is optional")
class SliderMatch(unittest.TestCase):

    def test_slide_match_finds_the_notch_centre(self):
        for tx, ty in [(100, 60), (200, 120), (320, 80)]:
            piece, hole = notch_scene(tx, ty)
            out = slider.match(piece, hole)
            self.assertEqual(list(out["target"]), [tx + 30, ty + 30])

    def test_pieces_reports_travel_from_the_piece_itself(self):
        piece, hole = notch_scene(300, 120)
        a = slider.SlideAlignment.pieces(piece, hole)
        # the piece tile sits at its own left edge in the strip image
        self.assertAlmostEqual(a.dx, 300.0, delta=2.0)
        self.assertEqual(a.piece_size[0], a.piece_size[1])

    def test_a_miss_is_an_error_not_a_guess(self):
        _piece, hole = notch_scene(300, 120)
        blank = np.zeros((300, 420, 3), np.uint8)
        with self.assertRaises(slider.SlideMatchError):
            slider.match(piece=blank, background=hole, min_confidence=0.9)

    def test_device_coordinates_follow_image_point(self):
        piece, hole = notch_scene(300, 120)
        a = slider.SlideAlignment.pieces(piece, hole)
        frame = Frame(hole, {"x": 100, "y": 200, "w": 210, "h": 150})
        got = a.in_device(frame, origin=(0, 0))
        # Retina capture: 420 px wide, 210 points wide -> halve, then offset
        self.assertAlmostEqual(got["target"][0], 100 + a.target_x / 2, delta=0.5)
        self.assertAlmostEqual(got["target"][1], 200 + a.target_y / 2, delta=0.5)
        self.assertAlmostEqual(got["dx"], a.dx / 2, delta=0.5)


@unittest.skipUnless(HAVE_CV, "OpenCV is optional")
class SliderGesture(unittest.TestCase):

    def test_ease_out_starts_fast_and_lands_soft(self):
        self.assertEqual(slider.ease_out(0), 0.0)
        self.assertEqual(slider.ease_out(1), 1.0)
        half = slider.ease_out(0.5)
        self.assertGreater(half, 0.5)          # past halfway at t=0.5
        steps = [slider.ease_out(i / 10) for i in range(11)]
        self.assertEqual(steps, sorted(steps))  # monotone

    def test_path_is_monotone_horizontal_with_a_small_wobble(self):
        pts = slider.ease_out_path(10, 500, 300, 500, steps=24, jitter=1.6,
                                   rng=np.random.default_rng(1))
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts[1:]]
        self.assertEqual(xs, sorted(xs))
        self.assertAlmostEqual(xs[0], 10, delta=0.01)
        self.assertAlmostEqual(xs[-1], 300, delta=0.01)
        # the wobble stays within a couple of pixels and settles at the end
        self.assertLessEqual(max(abs(y - 500) for y in ys), 2.01)
        self.assertLess(abs(pts[-1][1] - 500), 0.75)
        self.assertGreater(len({round(y * 10) for y in ys}), 1)

    def test_two_runs_are_not_identical(self):
        a = slider.ease_out_path(0, 0, 100, 0, rng=np.random.default_rng(1))
        b = slider.ease_out_path(0, 0, 100, 0, rng=np.random.default_rng(2))
        self.assertNotEqual([round(p[1], 3) for p in a], [round(p[1], 3) for p in b])

    def test_hold_before_up_is_in_range(self):
        for seed in range(20):
            h = slider.hold_between(np.random.default_rng(seed))
            self.assertGreaterEqual(h, slider.HOLD_MIN - 1e-9)
            self.assertLessEqual(h, slider.HOLD_MAX + 1e-9)

    def test_drag_to_emits_down_moves_hold_up(self):
        drv = ToyDriver([np.zeros((300, 420, 3), np.uint8)])
        out = slider.drag_to(drv, 10, 500, 300, 500)
        path, hold = drv.paths[-1]
        self.assertGreaterEqual(len(path), 10)
        self.assertEqual(drv.events[0][0], "down")
        self.assertEqual(drv.events[-1][0], "up")
        self.assertTrue(any(e[0] == "move" for e in drv.events))
        self.assertGreaterEqual(hold, slider.HOLD_MIN - 1e-9)
        self.assertLessEqual(hold, slider.HOLD_MAX + 1e-9)
        self.assertLessEqual(out["hold"], slider.HOLD_MAX + 1e-9)


@unittest.skipUnless(HAVE_CV, "OpenCV is optional")
class ReactiveLongPress(unittest.TestCase):

    def test_fill_fraction_reads_a_progress_bar(self):
        base = np.zeros((20, 100, 3), np.uint8)
        for pct in (0, 25, 50, 100):
            cur = base.copy()
            cur[:, :pct] = (0, 200, 0)
            got = hold.fill_fraction(base, cur) if pct else 0.0
            self.assertAlmostEqual(got, pct / 100.0, delta=0.02)

    def test_fill_fraction_ignores_small_noise(self):
        base = np.full((20, 100, 3), 120, np.uint8)
        cur = base.copy()
        cur[:, :50] = (121, 121, 121)              # 1-level noise
        self.assertEqual(hold.fill_fraction(base, cur), 0.0)

    def test_histogram_distance_separates_states(self):
        a = np.zeros((20, 20, 3), np.uint8)
        b = np.full((20, 20, 3), 200, np.uint8)
        self.assertEqual(hold.histogram_distance(a, a), 0.0)
        self.assertGreater(hold.histogram_distance(a, b), hold.HIST_DISTANCE)
        self.assertFalse(hold.state_changed(a, a))
        self.assertTrue(hold.state_changed(a, b))

    def test_pick_point_stays_inside_eight_pixel_centre_box(self):
        box = {"x": 100, "y": 200, "w": 120, "h": 40}
        seen = set()
        for seed in range(60):
            x, y = hold.pick_point(box, rng=np.random.default_rng(seed))
            self.assertLessEqual(abs(x - 160), 4.0001)
            self.assertLessEqual(abs(y - 220), 4.0001)
            seen.add((x, y))
        self.assertGreater(len(seen), 5)           # it actually moves around

    def test_press_releases_on_the_visual_trigger(self):
        """Frames are a progress bar filling: the press ends as soon as it is
        full, without waiting for the timeout."""
        w, h = 100, 20
        frames = []
        for pct in (0, 10, 40, 70, 100, 100):
            img = np.zeros((300, 420, 3), np.uint8)
            img[250:250 + h, 20:20 + pct] = (0, 200, 0)
            frames.append(img)
        drv = ToyDriver(frames)
        calls = []

        def clock():
            calls.append(1)
            return len(calls) * 0.05

        res = hold.long_press_reactive(drv, {"x": 20, "y": 250, "w": w, "h": h},
                                       timeout=15.0, interval=0.05, sleep=lambda s: None,
                                       clock=clock)
        self.assertTrue(res.done)
        self.assertEqual(res.reason, 'fill')
        self.assertLess(res.held, 15.0)
        self.assertEqual([e[0] for e in drv.events][0], "down")
        self.assertEqual([e[0] for e in drv.events][-1], "up")

    def test_timeout_always_lifts_the_finger(self):
        still = np.zeros((300, 420, 3), np.uint8)
        drv = ToyDriver([still] * 4)
        res = hold.long_press_reactive(drv, {"x": 20, "y": 250, "w": 100, "h": 20},
                                       timeout=0.2, interval=0.05, sleep=lambda s: None)
        self.assertFalse(res.done)
        self.assertEqual(res.reason, 'timeout')
        self.assertEqual(drv.events[-1][0], "up")   # never leave a finger down

    def test_state_change_releases_without_a_progress_bar(self):
        before = np.zeros((300, 420, 3), np.uint8)
        after = before.copy()
        after[100:150, 100:150] = 240
        drv = ToyDriver([before, before, after, after])
        res = hold.long_press_reactive(drv, {"x": 100, "y": 100, "w": 50, "h": 50},
                                       timeout=5.0, interval=0.05, sleep=lambda s: None)
        self.assertTrue(res.done)
        self.assertEqual(res.reason, 'state')


    def test_device_box_is_scaled_into_a_retina_frame(self):
        """screen() boxes are device points; a Retina capture is twice that.
        The same bar as above, given in points, must still release on fill."""
        frames = []
        for pct in (0, 40, 100, 100):
            img = np.zeros((600, 840, 3), np.uint8)
            img[500:540, 40:40 + 2 * pct] = (0, 200, 0)
            frames.append(img)
        drv = ToyDriver(frames, bounds=(0, 0, 420, 300))
        res = hold.long_press_reactive(drv, {"x": 20, "y": 250, "w": 100, "h": 20},
                                       device_box=True, timeout=5.0, interval=0.05,
                                       sleep=lambda s: None)
        self.assertTrue(res.done)
        _, x, y = drv.events[0]
        self.assertLessEqual(abs(x - 70), 4.0001)   # centre of the box, in points
        self.assertLessEqual(abs(y - 260), 4.0001)


@unittest.skipUnless(HAVE_CV, "OpenCV is optional")
class SliderSolve(unittest.TestCase):
    """The whole solve(): one capture in, one natural drag out, landing on the
    notch. This is the path phone_slide_align takes."""

    def test_solve_drags_the_piece_onto_the_notch(self):
        screen, box = slider_scene()
        drv = ToyDriver([screen])
        out = slider.solve(drv, piece_box=box, rng=np.random.default_rng(3))
        self.assertEqual(drv.events[0][0], "down")
        self.assertEqual(drv.events[-1][0], "up")
        # the finger starts on the piece's own centre ...
        self.assertAlmostEqual(drv.events[0][1], box["x"] + box["w"] / 2, delta=1.5)
        self.assertAlmostEqual(drv.events[0][2], box["y"] + box["h"] / 2, delta=1.5)
        # ... and lifts on the notch centre, 260 px to the right
        self.assertAlmostEqual(drv.events[-1][1], 330.0, delta=2.0)
        self.assertAlmostEqual(drv.events[-1][2], 150.0, delta=2.0)
        self.assertAlmostEqual(out["dx"], 260.0, delta=2.0)
        self.assertGreaterEqual(len(drv.events), 10)      # a path, not a swipe

    def test_solve_halves_a_retina_capture(self):
        screen, box = slider_scene(width=840, height=600, piece_x=80, piece_y=240,
                                   target_x=600, target_y=240)
        # notch_scene draws a 60 px tile; scale the scene to double for Retina
        big = cv2.resize(screen, (840, 600), interpolation=cv2.INTER_NEAREST)
        piece, hole = notch_scene(600, 240, size=120, width=840, height=600)
        screen = hole.copy()
        inside = piece[:, :, 3] > 0
        roi = screen[240:240 + piece.shape[0], 80:80 + piece.shape[1]]
        roi[inside] = piece[:, :, :3][inside]
        box = {"x": 80, "y": 240, "w": piece.shape[1], "h": piece.shape[0]}
        drv = ToyDriver([screen], bounds=(0, 0, 420, 300))     # points, half the pixels
        out = slider.solve(drv, piece_box=box, rng=np.random.default_rng(3))
        self.assertEqual(out["scale"], [0.5, 0.5])
        self.assertAlmostEqual(drv.events[-1][1], (660) / 2, delta=2.0)
        self.assertAlmostEqual(drv.events[-1][2], (240 + 60) / 2, delta=2.0)

    def test_solve_without_a_piece_box_is_an_error_not_a_guess(self):
        drv = ToyDriver([np.zeros((300, 420, 3), np.uint8)])
        with self.assertRaises(slider.SlideMatchError):
            slider.solve(drv)
        self.assertEqual(drv.events, [])          # nothing was touched

    def test_solve_takes_the_arguments_helpers_and_mcp_pass(self):
        """helpers.slide_align calls _slider.solve(drv, hold=hold, **kw) and the
        MCP tool adds piece_box/background_box; it did not exist at all."""
        import inspect
        self.assertTrue(callable(getattr(slider, "solve", None)))
        sig = inspect.signature(slider.solve)
        for name in ("driver", "hold", "piece_box", "background_box"):
            self.assertIn(name, sig.parameters)
        screen, box = slider_scene()
        drv = ToyDriver([screen])
        out = slider.solve(drv, hold=0.15, piece_box=box, background_box=None)
        self.assertAlmostEqual(out["hold"], 0.15, delta=0.001)
        self.assertEqual(drv.events[-1][0], "up")

if __name__ == "__main__":
    unittest.main()
