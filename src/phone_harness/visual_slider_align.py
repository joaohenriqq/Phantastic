"""Line up a slider piece with its target: the captcha gesture, done properly.

A slider captcha shows a cut-out piece (or a handle beside it) and a notch in
the background. Solving it is two separate problems:

  WHERE   ddddocr's slide_match returns the notch position in the background.
          It reports the CENTRE of the target, which is not the answer to
          "how far must the handle travel": what must land on the notch centre
          is the piece's own centre. `SlideAlignment` keeps both numbers and
          derives `dx`.

  HOW     a single linear swipe is a machine signature and, worse, lands
          imprecisely: the gesture accelerates from rest, so the release
          overshoots or undershoots by several pixels. `ease_out_path` builds
          the motion people actually make: fast off the mark, decelerating
          into the target, a breath of vertical wobble, and a short hold before
          the finger lifts so the phone has time to read the final position.

Nothing here touches a device. Pass a Driver (driver.py): BackendDriver wraps
an Android or iPhone backend, and a test driver replays a still frame and
records the touch events.

    align = SlideAlignment.pieces(piece_img, background_img)
    solve_alignment(driver, align, origin=(cx, cy))
"""
import math
import random

import numpy as np

from . import driver as drv

# --- where ---------------------------------------------------------------

def _bbox(img):
    """Tight bounding box (x1, y1, x2, y2) of the non-transparent area.

    A PNG piece usually comes as RGBA with the slider shape cut out; the box
    has to shrink to that shape or the centre is off. An image with no alpha
    (or fully opaque) keeps its whole frame."""
    if img.ndim == 2 or img.shape[2] == 3:
        return 0, 0, img.shape[1], img.shape[0]
    alpha = img[:, :, 3]
    ys, xs = np.where(alpha > 8)
    if len(xs) == 0:
        return 0, 0, img.shape[1], img.shape[0]
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


class SlideMatchError(RuntimeError):
    """slide_match found nothing, or the match is too weak to act on."""


def _read_image(img, flags):
    """ndarray, path or PNG bytes -> ndarray readable by cv2."""
    import cv2
    if isinstance(img, np.ndarray):
        return img
    if isinstance(img, (bytes, bytearray)):
        return cv2.imdecode(np.frombuffer(img, np.uint8), flags)
    if isinstance(img, str):
        return cv2.imread(img, flags)
    return img


def _ddddocr():
    import ddddocr
    try:
        return ddddocr.DdddOcr(show_ad=False)
    except TypeError:                     # older releases take no show_ad
        return ddddocr.DdddOcr()


def _edge_density(img):
    """Share of pixels that sit on an edge. A blank or near-blank piece has
    none, and ddddocr answers such a piece with confidence 1.0 and an
    arbitrary position: worse than an error, because it looks certain."""
    import cv2
    if img.ndim == 3 and img.shape[2] == 4:
        alpha = img[:, :, 3]
        rgb = img[:, :, :3]
        gray = cv2.cvtColor(rgb, cv2.COLOR_BGR2GRAY)
        mask = alpha > 8
        edges = cv2.Canny(gray, 50, 150) > 0
        total = int(mask.sum())
        return float((edges & mask).sum()) / total if total else 0.0
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    edges = cv2.Canny(gray, 50, 150) > 0
    return float(edges.mean())


def match(piece, background, simple_target=False, min_confidence=0.0, ocr=None):
    """Raw slide_match on two images (ndarray, path or PNG bytes).

    Returns the dict ddddocr gives: {target: [x, y], target_x, target_y,
    confidence}. Raises SlideMatchError on a miss or a match weaker than
    `min_confidence`. Leave min_confidence at 0: ddddocr's confidences are
    not calibrated (an observed true match scored 0.29)."""
    import cv2
    ocr = ocr or _ddddocr()

    def as_png(img):
        if isinstance(img, (bytes, bytearray, str)):
            return img
        ok, buf = cv2.imencode(".png", img)
        if not ok:
            raise SlideMatchError("could not encode the image for slide_match")
        return buf.tobytes()

    piece_img = _read_image(piece, cv2.IMREAD_UNCHANGED)
    if piece_img is not None and _edge_density(piece_img) < 0.002:
        raise SlideMatchError(
            "the piece has no visible edge to match; a blank or occluded "
            "piece is refused rather than answered with a guess")
    try:
        out = ocr.slide_match(as_png(piece), as_png(background),
                              simple_target=simple_target)
    except Exception as e:                # ddddocr raises its own error types
        raise SlideMatchError(f"slide_match found no match: {e}") from None
    if not out or "target" not in out:
        raise SlideMatchError("slide_match returned no target")
    if out.get("confidence", 1.0) < min_confidence:
        raise SlideMatchError(
            f"slide_match confidence {out.get('confidence'):.2f} is below "
            f"{min_confidence:.2f}; refusing to drag on a guess")
    return out


class SlideAlignment:
    """Where the notch is, and how far the piece must travel to cover it."""
    __slots__ = ("target_x", "target_y", "dx", "confidence", "piece_size",
                 "piece_box")

    def __init__(self, target_x, target_y, dx, confidence=1.0,
                 piece_size=None, piece_box=None):
        self.target_x = float(target_x)
        self.target_y = float(target_y)
        self.dx = float(dx)
        self.confidence = float(confidence)
        self.piece_size = piece_size
        self.piece_box = piece_box

    def __repr__(self):
        return (f"SlideAlignment(target=({self.target_x:.1f}, {self.target_y:.1f}), "
                f"dx={self.dx:.1f}, confidence={self.confidence:.2f})")

    @classmethod
    def from_match(cls, result, piece_center=(0.0, 0.0), piece_size=None):
        """From a slide_match dict. slide_match reports the CENTRE of the notch
        it found; `piece_center` is where the piece's own centre sits in the
        same image, and the travel is the difference."""
        tx, ty = result.get("target", (result.get("target_x"), result.get("target_y")))
        if tx is None or ty is None:
            raise SlideMatchError("slide_match result has no target")
        cx, cy = piece_center
        return cls(tx, ty, dx=tx - cx, confidence=result.get("confidence", 1.0),
                   piece_size=piece_size)

    @classmethod
    def pieces(cls, piece_img, background_img, simple_target=False,
               min_confidence=0.0, ocr=None):
        """From the two images as the phone shows them.

        The piece image is usually a strip the same height as the background
        with the tile cut out; `_bbox` finds the tile. Notch centre comes from
        slide_match. dx is then the travel from the tile's own centre."""
        import cv2
        piece_img = _read_image(piece_img, cv2.IMREAD_UNCHANGED)
        if piece_img is None:
            raise SlideMatchError("could not read the piece image")
        background_img = _read_image(background_img, cv2.IMREAD_COLOR)
        if background_img is None:
            raise SlideMatchError("could not read the background image")
        x1, y1, x2, y2 = _bbox(piece_img)
        box = {"x": x1, "y": y1, "w": x2 - x1, "h": y2 - y1}
        cx, cy = x1 + (x2 - x1) / 2.0, y1 + (y2 - y1) / 2.0
        res = match(piece_img, background_img, simple_target=simple_target,
                    min_confidence=min_confidence, ocr=ocr)
        tx, ty = res.get("target", (res.get("target_x"), res.get("target_y")))
        if tx is None:
            raise SlideMatchError("slide_match result has no target")
        return cls(tx, ty, dx=tx - cx, confidence=res.get("confidence", 1.0),
                   piece_size=(x2 - x1, y2 - y1), piece_box=box)

    def in_device(self, frame, origin=(0, 0)):
        """Target and travel in device coordinates for `frame`.

        `origin` is where the piece sits in the frame (its centre, in image
        pixels). The scale is the one conversion helpers.image_point() does:
        identity on Android, half on a Retina screenshot of the iPhone window."""
        iw, ih = frame.size
        b = frame.bounds or {"x": 0, "y": 0, "w": iw, "h": ih}
        sx, sy = b["w"] / iw, b["h"] / ih
        ox, oy = origin
        return {
            "start": (b["x"] + ox * sx, b["y"] + oy * sy),
            "target": (b["x"] + self.target_x * sx, b["y"] + self.target_y * sy),
            "dx": self.dx * sx,
            "target_img": (self.target_x, self.target_y),
            "scale": (sx, sy),
        }


# --- how -----------------------------------------------------------------

# Defaults from the brief, in one place so tests and callers share them.
HOLD_MIN, HOLD_MAX = 0.12, 0.20           # stillness before UP, seconds
JITTER_DEFAULT = 1.6                      # vertical wobble, px (1-2)


def ease_out(t, power=2.4):
    """Deceleration curve on [0, 1]: starts at full speed, eases into rest.
    t=0 -> 0, t=1 -> 1, never overshoots."""
    t = min(max(t, 0.0), 1.0)
    return 1.0 - (1.0 - t) ** power


def ease_out_path(x0, y0, x1, y1, steps=22, jitter=JITTER_DEFAULT,
                  duration=0.55, rng=None, jitter_mode="sway"):
    """The gesture's points: [(x, y, delay_s), ...] for Driver.touch_path.

    The first point is the DOWN position, every later point is a MOVE with the
    delay that precedes it.

      * horizontal progress follows ease_out over `duration`, split into
        `steps` micro-moves, so the finger leaves fast and settles slowly
        instead of stopping dead;
      * a small vertical wobble (`jitter` px, 1-2 by default) rides on top: a
        low-frequency sway plus per-step noise, so no two runs are the same
        shape. It fades out in the last quarter and the landing point is exact:
        the last thing the phone reads must be the intended row;
      * the settling hold before UP belongs to the driver (touch_path's hold),
        not to the path, so the same path can be replayed at other speeds.

    Coordinates are rounded: device coordinates are whole pixels on Android
    and whole points on iOS."""
    rng = rng or random
    steps = max(4, int(steps))
    duration = max(0.05, float(duration))
    dx, dy = x1 - x0, y1 - y0

    total = max(duration, steps * 0.006)
    phase = 0.0
    sway = rng.uniform(-1.0, 1.0)
    points = [(round(x0), round(y0), 0.0)]
    prev_e = 0.0
    for i in range(1, steps + 1):
        frac = i / steps
        e = ease_out(frac)
        dt = max(total * max(0.0, e - prev_e), 0.006)
        prev_e = e
        phase += dt
        x = x0 + dx * e
        fade = 1.0 if frac < 0.75 else max(0.0, (1.0 - frac) / 0.25)
        if frac >= 1.0:
            wobble = 0.0
        elif jitter_mode == "sway":
            wobble = fade * jitter * (
                0.6 * math.sin(phase * 9.0 + sway * math.pi)
                + 0.4 * rng.uniform(-1.0, 1.0))
        else:
            wobble = fade * jitter * rng.uniform(-1.0, 1.0)
        points.append((round(x), round(y0 + dy * e + wobble), dt))
    points[-1] = (round(x1), round(y1), points[-1][2])
    return points


def hold_between(rng=None, lo=HOLD_MIN, hi=HOLD_MAX):
    """The stabilising pause before UP: 120-200 ms by default."""
    rng = rng or random
    return rng.uniform(lo, hi)


def drag_to(driver, x0, y0, x1, y1, hold=None, rng=None, **kw):
    """Travel a finger from (x0, y0) to (x1, y1) with the natural gesture.

    Returns what was done, points included, for a caller's log or a test."""
    rng = rng or random
    points = ease_out_path(x0, y0, x1, y1, rng=rng, **kw)
    hold = hold_between(rng) if hold is None else hold
    driver.touch_path(points, hold=hold)
    return {"from": (x0, y0), "to": (x1, y1), "points": points, "hold": hold}


def solve_alignment(driver, align, origin, frame=None, **kw):
    """Carry the finger from the piece's centre to the notch centre.

    `align` is a SlideAlignment, `origin` the piece centre in image pixels
    (from a box), `frame` the capture the alignment was computed on (grabbed
    when omitted)."""
    frame = frame or driver.grab()
    plan = align.in_device(frame, origin)
    sx, sy = plan["start"]
    tx, ty = plan["target"]
    done = drag_to(driver, sx, sy, tx, ty, **kw)
    done.update({"dx": plan["dx"], "alignment": align, "frame_size": frame.size})
    return done


def capture_crops(driver, piece_box, background_box=None):
    """Grab the screen once and return (frame, piece_img, background_img) for
    the two regions. A captcha whose piece and notch are in one picture needs
    no second round trip."""
    frame = driver.grab()
    piece, _ = drv.crop(frame.image, piece_box)
    if background_box is None:
        background = frame.image
    else:
        background, _ = drv.crop(frame.image, background_box)
    return frame, piece, background


def _hide(img, box, pad=3):
    """A copy of `img` with `box` painted over in the surrounding tone.

    The piece is drawn on top of the same background that holds the notch; left
    as is, slide_match finds the piece where it already sits and answers
    dx = 0. Painting the piece out leaves the notch as the only thing the piece
    can line up with."""
    import cv2
    b = drv.box_of(box)
    out = img.copy()
    h, w = out.shape[:2]
    x1 = max(0, b["x"] - pad)
    y1 = max(0, b["y"] - pad)
    x2 = min(w, b["x"] + b["w"] + pad)
    y2 = min(h, b["y"] + b["h"] + pad)
    if x2 <= x1 or y2 <= y1:
        return out
    ring = np.concatenate([out[max(0, y1 - 12):y1].reshape(-1, out.shape[2]),
                           out[y2:min(h, y2 + 12)].reshape(-1, out.shape[2])]) \
        if h > 12 else out.reshape(-1, out.shape[2])
    fill = np.median(ring, axis=0).astype(out.dtype) if len(ring) else 0
    out[y1:y2, x1:x2] = fill
    return out


def align_in_frame(frame, piece_box, background_box=None, min_confidence=0.0,
                   hide_piece=True, **kw):
    """Where the notch is, in the frame's own pixels, from one capture.

    `piece_box` is the piece as the screenshot shows it (frame pixels, the
    space helpers.image_point() takes); `background_box` defaults to the whole
    screenshot. Returns (alignment, origin): `origin` is the piece's centre in
    frame pixels, which is what in_device() turns into a touch point."""
    piece, (px, py) = drv.crop(frame.image, piece_box)
    if background_box is None:
        background, (bx, by) = frame.image, (0, 0)
    else:
        background, (bx, by) = drv.crop(frame.image, background_box)
    masked = hide_piece and background_box is None
    try:
        if masked:
            background = _hide(background, piece_box)
        a = SlideAlignment.pieces(piece, background, min_confidence=min_confidence, **kw)
    except SlideMatchError:
        if not masked:
            raise
        # masking may have painted over the notch itself: try the raw frame
        background, (bx, by) = frame.image, (0, 0)
        a = SlideAlignment.pieces(piece, background, min_confidence=min_confidence, **kw)
    x1, y1, x2, y2 = _bbox(_read_image(piece, -1))
    origin = (px + x1 + (x2 - x1) / 2.0, py + y1 + (y2 - y1) / 2.0)
    target = (bx + a.target_x, by + a.target_y)
    return SlideAlignment(target[0], target[1], dx=target[0] - origin[0],
                          confidence=a.confidence, piece_size=a.piece_size,
                          piece_box=a.piece_box), origin


def solve(driver, hold=None, piece_box=None, background_box=None,
          min_confidence=0.0, rng=None, hide_piece=True, **kw):
    """Grab the screen once, find the notch, drag the piece onto it.

    `piece_box` says where the piece is in the screenshot; without it there is
    nothing to match and no finger to place, so it is required. `**kw` goes to
    ease_out_path (steps, jitter, duration, jitter_mode). Returns the plan and
    what the gesture did, all in device coordinates."""
    if not piece_box:
        raise SlideMatchError(
            "pass piece_box={x, y, w, h} in screenshot pixels: the piece to drag")
    frame = driver.grab()
    align, origin = align_in_frame(frame, piece_box, background_box,
                                   min_confidence=min_confidence,
                                   hide_piece=hide_piece)
    done = solve_alignment(driver, align, origin, frame=frame, hold=hold,
                           rng=rng, **kw)
    plan = align.in_device(frame, origin)
    return {
        "from": [round(v, 1) for v in plan["start"]],
        "target": [round(v, 1) for v in plan["target"]],
        "dx": round(plan["dx"], 1),
        "confidence": round(align.confidence, 3),
        "hold": round(done["hold"], 3),
        "moves": len(done["points"]) - 1,
        "frame_size": list(frame.size),
        "scale": [round(v, 4) for v in plan["scale"]],
    }
