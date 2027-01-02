"""Hold a button down until the app says it is done: reactive long press.

Some controls only work while the finger is down. A "hold to delete", a "hold
to record" and a progress bar that fills while pressed all take the same
shape: DOWN, wait while something visibly happens, UP at the right moment.

The wrong way is `duration=3.0` and hoping. Too short and the app cancels;
too long and the app keeps counting, or a context menu opens after the action
already finished. So this module watches the screen while the finger is down
and lifts the moment the bar is full or the control changes state.

    box     {x, y, w, h} of the button, in image pixels of the frame
    press   pick_point(box) — the centre plus a small random offset, so the
            phone never sees the same touch point twice
    watch   every `interval` seconds grab a frame and look at the button (or
            at the progress bar inside it):
              * fill_fraction — how much of the bar's width changed compared
                with the frame taken just before DOWN, i.e. how full it is;
              * state_changed — the region's colour histogram moved enough to
                say the control entered another state (checked, done, red).
            Whichever fires first ends the hold.
    lift    UP after a 50-120 ms reaction delay, not the instant it is seen,
            and never later than `timeout` (15 s by default).

Same Driver interface as visual_slider_align, so this runs on Android and on
iPhone Mirroring without knowing which is which.
"""
import random
import time

import numpy as np

from . import driver as drv
from .visual_slider_align import HOLD_MAX, HOLD_MIN

# Defaults from the brief.
DEFAULT_TIMEOUT = 15.0
DEFAULT_INTERVAL = 0.10
JITTER_PX = 4
UP_DELAY_MIN, UP_DELAY_MAX = 0.05, 0.12

# How much a pixel has to change (0-255, per channel max) to count as changed.
PIXEL_DELTA = 18
# A fill fraction at or above this is "the bar reached the end".
FILL_DONE = 0.97
# Bhattacharyya distance between colour histograms that means "another state".
HIST_DISTANCE = 0.30


class PressResult(dict):
    """What happened, as a dict that also reads as attributes.

    done       True if a visual trigger ended the hold (not the timeout)
    reason     'fill' | 'state' | 'timeout' | 'gone' | 'aborted'
    point      (x, y) the finger was put down at, device coordinates
    held       seconds between DOWN and UP
    up_delay   the reaction delay before UP, seconds
    samples    how many frames were inspected while down
    fill       the last measured fill fraction of the bar
    distance   the last histogram distance of the button region
    """
    __getattr__ = dict.__getitem__


def pick_point(box, image_size=None, jitter=JITTER_PX, rng=None):
    """A point inside `box`, the centre plus a random offset of up to `jitter`
    pixels on each axis, clamped so it never leaves the box.

    box is {x, y, w, h} in image pixels; `image_size` (w, h) clamps to the
    frame too, so a box touching the edge still yields a valid point."""
    rng = rng or random
    cx = box["x"] + box["w"] / 2.0
    cy = box["y"] + box["h"] / 2.0
    # never step outside the box, and not within a pixel of its border
    mx = max(0.0, min(jitter, box["w"] / 2.0 - 1.0))
    my = max(0.0, min(jitter, box["h"] / 2.0 - 1.0))
    x = cx + rng.uniform(-mx, mx)
    y = cy + rng.uniform(-my, my)
    if image_size:
        w, h = image_size
        x = min(max(x, 0.0), w - 1.0)
        y = min(max(y, 0.0), h - 1.0)
    return x, y


def _bgr(roi):
    """Region as 3-channel BGR, whatever came in."""
    from .driver import as_bgr
    return as_bgr(roi)


def fill_fraction(baseline, current, pixel_delta=PIXEL_DELTA):
    """How much of a progress bar is filled, 0..1.

    `baseline` is the bar's region taken just before the touch; `current` the
    same region now. A pixel counts as changed when any channel moved by more
    than `pixel_delta`. A column of the region counts as filled when more than
    half of its pixels changed, which ignores the anti-aliased leading edge and
    a one-pixel jitter between captures. The bar fills from the left, so the
    filled run is the leading columns; a bar drawn whole (right to left, or a
    full block that only appears at the end) still gets a sensible answer from
    its outermost filled column."""
    if baseline.shape[:2] != current.shape[:2]:
        raise ValueError("baseline and current regions differ in size")
    b = _bgr(baseline).astype(np.int16)
    c = _bgr(current).astype(np.int16)
    changed = np.abs(c - b).max(axis=2) > pixel_delta
    if changed.size == 0:
        return 0.0
    h, w = changed.shape
    columns = changed.mean(axis=0) > 0.5
    if not columns.any():
        return 0.0
    if columns[0]:
        unfilled = np.where(~columns)[0]
        filled = int(unfilled[0]) if len(unfilled) else w
    else:
        filled = int(np.where(columns)[0][-1]) + 1
    return min(1.0, max(0.0, filled / float(w)))


def color_histogram(roi, bins=8):
    """Normalised 3-channel colour histogram of a region, as a flat vector."""
    import cv2
    bgr = _bgr(roi)
    h = cv2.calcHist([bgr], [0, 1, 2], None, [bins, bins, bins],
                     [0, 256, 0, 256, 0, 256]).flatten()
    total = h.sum()
    return h / total if total > 0 else h


def histogram_distance(a, b, bins=8):
    """Bhattacharyya distance between two regions' colour histograms, 0..1.
    0 = identical, 1 = nothing in common."""
    import cv2
    ha, hb = color_histogram(a, bins), color_histogram(b, bins)
    if ha.shape != hb.shape:
        return 1.0
    d = cv2.compareHist(ha.astype(np.float32), hb.astype(np.float32),
                        cv2.HISTCMP_BHATTACHARYYA)
    return float(min(1.0, max(0.0, d)))


def state_changed(baseline, current, threshold=HIST_DISTANCE, bins=8):
    """True when the region's colours moved enough to be another state."""
    return histogram_distance(baseline, current, bins) >= threshold


def press_point(driver, box, image_size=None, rng=None):
    """The point to press for `box` (image pixels), in device coordinates."""
    frame_size = image_size
    if frame_size is None:
        frame_size = driver.grab().size
    x, y = pick_point(box, image_size=frame_size, rng=rng)
    b = driver.bounds() or {"x": 0, "y": 0, "w": frame_size[0], "h": frame_size[1]}
    return (b["x"] + x * b["w"] / frame_size[0],
            b["y"] + y * b["h"] / frame_size[1])


def _to_image_box(frame, box):
    """A device-space box in this frame's pixels (Retina doubles it)."""
    b = drv.box_of(box)
    x1, y1 = drv.from_device(frame, b["x"], b["y"])
    x2, y2 = drv.from_device(frame, b["x"] + b["w"], b["y"] + b["h"])
    return drv.box_of((x1, y1, x2, y2))


def long_press_reactive(driver, box, bar_box=None, timeout=DEFAULT_TIMEOUT,
                        interval=DEFAULT_INTERVAL, rng=None, up_delay=None,
                        fill_done=FILL_DONE, hist_threshold=HIST_DISTANCE,
                        pixel_delta=PIXEL_DELTA, clock=time.monotonic,
                        sleep=time.sleep, on_sample=None, device_box=False):
    """Hold `box` down until the bar fills or the control changes state.

    box       {x, y, w, h} of the button, image pixels (device coordinates,
              as screen() gives them, with device_box=True).
    bar_box   {x, y, w, h} of the progress bar if it is its own region;
              defaults to box itself.
    timeout   safety limit on the hold, seconds (15 by default).
    interval  time between screen samples, seconds (0.1 by default).
    up_delay  (min, max) reaction time between seeing the trigger and UP.
    clock     time source, injectable for tests.
    sleep     wait function, injectable for tests.
    on_sample called with each sample dict, if given.

    Returns a PressResult. DOWN always gets its UP, even on timeout or error:
    an abandoned down touch leaves the phone thinking a finger is still on the
    glass."""
    rng = rng or random
    bar_box = bar_box or box
    dmin, dmax = up_delay or (UP_DELAY_MIN, UP_DELAY_MAX)

    frame = driver.grab()
    if device_box:
        box = _to_image_box(frame, box)
        bar_box = _to_image_box(frame, bar_box)
    base_button, _ = drv.crop(frame.image, box)
    base_bar, _ = drv.crop(frame.image, bar_box)
    x, y = pick_point(box, image_size=frame.size, rng=rng)
    b = frame.bounds or {"x": 0, "y": 0, "w": frame.size[0], "h": frame.size[1]}
    sx, sy = b["w"] / frame.size[0], b["h"] / frame.size[1]
    px, py = b["x"] + x * sx, b["y"] + y * sy

    driver.touch("down", px, py)
    started = clock()
    fill, dist, reason, samples = 0.0, 0.0, "timeout", 0
    saw_partial = False
    held = 0.0
    delay = 0.0
    try:
        while True:
            now = clock()
            remaining = timeout - (now - started)
            if remaining <= 0:
                reason = "timeout"
                break
            # sleep one interval, but never past the timeout
            sleep(min(interval, remaining))
            frame = driver.grab()
            try:
                cur_button, _ = drv.crop(frame.image, box)
                cur_bar, _ = drv.crop(frame.image, bar_box)
            except ValueError:
                reason = "gone"                 # region vanished: screen moved on
                break
            samples += 1
            fill = fill_fraction(base_bar, cur_bar, pixel_delta)
            dist = histogram_distance(base_button, cur_button)
            if on_sample:
                on_sample({"t": clock() - started, "fill": fill, "distance": dist})
            if fill >= fill_done:
                # The whole region changed at once (a button turning green)
                # is a state change, not a bar that filled up. Only a bar seen
                # part-full on the way counts as 'fill'.
                reason = "fill" if saw_partial else "state"
                break
            if fill > 0.02:
                saw_partial = True             # a bar under way: keep holding
                continue
            if dist >= hist_threshold:
                reason = "state"
                break
    except BaseException:
        reason = "aborted"
        raise
    finally:
        held = clock() - started
        delay = rng.uniform(dmin, dmax) if (dmin or dmax) else 0.0
        if delay > 0:
            sleep(delay)
        driver.touch("up", px, py)
    return PressResult(done=reason in ("fill", "state"), reason=reason,
                       point=(px, py), image_point=(x, y), held=held,
                       up_delay=delay, samples=samples, fill=fill,
                       distance=dist)


def press_and_hold(driver, box, **kw):
    """Alias with a plainer name: press the button and hold until it finishes."""
    return long_press_reactive(driver, box, **kw)
