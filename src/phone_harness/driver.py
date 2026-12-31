"""The narrow interface the seeing/gesturing modules talk to a phone through.

`visual_slider_align`, `reactive_long_press` and `screen_extract` need four
things and nothing more: the screen as pixels, the window bounds, low-level
touch events, and whatever text/tree the device can give. Keeping the surface
that small is what makes them testable from still images — a test driver hands
out a canned frame and records the touches it receives.

A transport.Backend (Android, iPhone Mirroring, cloud phone) drops straight
in through BackendDriver. Nothing here knows which platform it is driving;
the coordinate conversion uses the same rule as helpers.image_point():

    device = bounds.origin + image_pixel * bounds.size / image_size

which is the identity on Android (screenshot is display pixels, bounds is the
display) and halves on a Retina Mac screenshot of the iPhone window.
"""
import time


class Frame:
    """One capture: the picture, where it came from on the device, its size."""
    __slots__ = ("image", "bounds", "path")

    def __init__(self, image, bounds, path=None):
        self.image = image
        self.bounds = bounds
        self.path = path

    @property
    def size(self):
        """(width, height) in image pixels."""
        h, w = self.image.shape[:2]
        return w, h


class Driver:
    """What the vision modules need from a device."""
    name = "driver"
    # Seconds one extra touch event costs before it reaches the phone. Adb's
    # `input motionevent` is a fresh process per event (~120 ms); Quartz posts
    # in about a millisecond. Only used to pick sane gesture timing.
    event_cost = 0.0

    def grab(self):
        """A fresh Frame."""
        raise NotImplementedError

    def bounds(self):
        """The window rectangle {x, y, w, h} in device coordinates."""
        raise NotImplementedError

    def touch(self, action, x, y):
        """One low-level touch event: action in 'down' | 'move' | 'up'."""
        raise NotImplementedError

    def touch_path(self, path, hold=0.0):
        """Down at path[0], a move for each later point, hold, up.

        path is [(x, y, delay_s)]: the delay is how long to wait *before* that
        point. Drivers that can batch (adb) override this; the default is the
        honest one-event-at-a-time version.
        """
        x0, y0 = path[0][0], path[0][1]
        self.touch("down", x0, y0)
        last = (x0, y0)
        try:
            for x, y, delay in path[1:]:
                if delay > 0:
                    time.sleep(delay)
                self.touch("move", x, y)
                last = (x, y)
            if hold > 0:
                time.sleep(hold)
        finally:
            self.touch("up", last[0], last[1])

    def text(self, min_confidence=0.3):
        """[{text, x, y, w, h, confidence, source}] like helpers.screen()."""
        return []

    def tree(self):
        """[{text, desc, id, class, clickable, x, y, w, h}] where the device
        has an accessibility tree (Android), else None."""
        return None

    def supports(self, op):
        return True


class BackendDriver(Driver):
    """A transport.Backend as a Driver. Ops are the transport vocabulary."""

    def __init__(self, backend):
        self.backend = backend
        self.name = getattr(backend, "name", "backend")
        self.event_cost = 0.012 if self.name == "iphone-mirroring" else 0.12

    def grab(self):
        import cv2
        path, bounds = self.backend.send("screen.capture")
        image = cv2.imread(path)
        if image is None:
            raise RuntimeError(f"could not read the capture at {path}")
        return Frame(image, bounds, path)

    def bounds(self):
        return self.backend.send("screen.require")

    def touch(self, action, x, y):
        return self.backend.send("input.touch", action=action, x=x, y=y)

    def touch_path(self, path, hold=0.0):
        return self.backend.send("input.touch", action="path", path=path, hold=hold)

    def supports(self, op):
        return self.backend.supports(op)

    def text(self, min_confidence=0.3):
        return self.backend.send("screen.text", min_confidence=min_confidence)

    def tree(self):
        if not self.supports("tree"):
            return None
        return self.backend.send("tree")


def to_device(frame, x, y):
    """An image pixel (x, y) in device coordinates for the same frame."""
    b = frame.bounds or {"x": 0, "y": 0, "w": frame.size[0], "h": frame.size[1]}
    iw, ih = frame.size
    return (b["x"] + x * b["w"] / iw, b["y"] + y * b["h"] / ih)


def from_device(frame, x, y):
    """A device coordinate back into image pixels."""
    b = frame.bounds or {"x": 0, "y": 0, "w": frame.size[0], "h": frame.size[1]}
    iw, ih = frame.size
    if not b["w"] or not b["h"]:
        return x, y
    return ((x - b["x"]) * iw / b["w"], (y - b["y"]) * ih / b["h"])


def as_bgr(image):
    """Any ndarray (BGRA, gray) as 3-channel BGR, without copying when it
    already is."""
    if image.ndim == 2:
        import cv2
        return cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    if image.shape[2] == 4:
        return image[:, :, :3]
    return image


def box_of(item):
    """{x, y, w, h} for a box dict (screen()/tree() node) or (x1,y1,x2,y2)."""
    if isinstance(item, dict):
        x, y, w, h = item["x"], item["y"], item["w"], item["h"]
        return {"x": int(round(x)), "y": int(round(y)),
                "w": int(round(w)), "h": int(round(h))}
    x1, y1, x2, y2 = item
    return {"x": int(round(min(x1, x2))), "y": int(round(min(y1, y2))),
            "w": int(round(abs(x2 - x1))), "h": int(round(abs(y2 - y1)))}


def crop(image, box, pad=0):
    """The sub-image for a box, clamped to the frame. Returns (roi, (x, y))
    where (x, y) is the crop's origin in the frame."""
    b = box_of(box)
    h, w = image.shape[:2]
    x1 = max(0, b["x"] - pad)
    y1 = max(0, b["y"] - pad)
    x2 = min(w, b["x"] + b["w"] + pad)
    y2 = min(h, b["y"] + b["h"] + pad)
    if x2 <= x1 or y2 <= y1:
        raise ValueError(f"box {b} is outside the {w}x{h} frame")
    return image[y1:y2, x1:x2], (x1, y1)
