"""One capture, whole screen, structured: text rows, prices and photos.

Reading a menu by screenshots and an agent's eyes costs a capture, an OCR and a
model call per screen. This does it in a single pass on the machine:

  * text boxes come from the device (accessibility tree on Android) or one
    batch OCR (Vision on the iPhone) and are grouped into visual ROWS;
  * a row is classified: a price (R$ 12,90), an item name, a description;
  * name + price + description on the same card become ONE item;
  * photo blocks are found on the pixels, cropped and written beside the JSON.

Walk the whole list with `walk()`: it captures, extracts, scrolls by less than
a screen, drops what it has already seen and stops when the screen stops
changing. One call, no agent round trips, and the result is JSON you can diff
between days and between stores.
"""
import hashlib
import json
import re
import time

PRICE_RE = re.compile(r"(?:R\$\s*)?(\d{1,4}(?:[.,]\d{3})*(?:[.,]\d{2}))\s*(?:R\$)?")
MONEY_RE = re.compile(r"(?:R\$\s*)?(\d{1,3}(?:\.\d{3})+(?:,\d{2})|\d+(?:,\d{2})|\d+\.\d{2})")
RATING_RE = re.compile(r"^\d[.,]\d$|^\(\d+\)$|^\d+(\s*[-–]\s*\d+)?\s*(min|km)$", re.I)


def _center(b):
    return b["x"] + b.get("w", 0) / 2.0, b["y"] + b.get("h", 0) / 2.0


def _rows(boxes, tol=None):
    """Group boxes that share a line: same vertical band, left to right."""
    if not boxes:
        return []
    tol = tol if tol is not None else max(8.0, sorted(b.get("h", 24) for b in boxes)[len(boxes) // 2] * 0.6)
    ordered = sorted(boxes, key=lambda b: (_center(b)[1], b["x"]))
    rows = []
    for b in ordered:
        cy = _center(b)[1]
        for row in rows:
            if abs(row["y"] - cy) <= tol:
                row["boxes"].append(b)
                row["y"] = sum(_center(x)[1] for x in row["boxes"]) / len(row["boxes"])
                break
        else:
            rows.append({"y": cy, "boxes": [b]})
    for row in rows:
        row["boxes"].sort(key=lambda b: b["x"])
        row["text"] = " ".join((b.get("text") or "").strip() for b in row["boxes"]).strip()
        row["x"] = min(b["x"] for b in row["boxes"])
        row["y"] = min(b["y"] for b in row["boxes"])
        row["w"] = max(b["x"] + b.get("w", 0) for b in row["boxes"]) - row["x"]
        row["h"] = max(b["y"] + b.get("h", 0) for b in row["boxes"]) - row["y"]
    rows.sort(key=lambda r: r["y"])
    return rows


def _money(text):
    m = MONEY_RE.search(text or "")
    if not m:
        return None
    raw = m.group(1).replace(".", "").replace(",", ".")
    try:
        return round(float(raw), 2)
    except ValueError:
        return None


def _is_noise(text):
    t = (text or "").strip()
    if not t:
        return True
    return bool(RATING_RE.match(t))


def read_rows(boxes):
    """Rows with their role: 'item' (name with a price), 'price', 'desc',
    'heading' (short, no price) or 'noise'."""
    rows = []
    for r in _rows(boxes):
        t = r["text"]
        price = _money(t)
        has_price = price is not None
        # "12,90" alone, or with R$, is a price; a name that merely CONTAINS a
        # number ("Combo 4 por 10,00") is an item whose price is in the name.
        rest = MONEY_RE.sub("", t).strip(" -–|•·")
        role = "noise" if _is_noise(t) else (
            "item" if has_price and len(rest) >= 3 else
            "price" if has_price else
            "heading" if len(t) <= 40 and t.upper() == t and any(ch.isalpha() for ch in t) else
            "desc")
        rows.append({**r, "price": price, "role": role, "rest": rest})
    return rows


def build_items(rows, image_box=None):
    """Card-shaped items: a name row, its price and any description under it,
    until the next name. Works for iFood/99Food lists where the price sits on
    the name row or right under it."""
    items = []
    cur = None
    for r in rows:
        if r["role"] == "noise":
            continue
        if r["role"] in ("item", "price"):
            name = r["rest"] if r["role"] == "item" else ""
            price = r["price"]
            if cur is not None and cur["price"] is None and cur.get("_open") and r["role"] == "price":
                cur["price"] = price
                cur["box"] = _union(cur["box"], r)
                cur["price_text"] = r["text"]
                continue
            if cur is not None and cur["name"] and not price and r["role"] == "item":
                cur["price"] = None
            cur = {"name": name, "price": price, "description": "",
                   "box": {k: r[k] for k in ("x", "y", "w", "h")},
                   "price_text": r["text"] if price is not None else "",
                   "_open": True}
            items.append(cur)
        elif r["role"] == "desc" and cur is not None and cur["_open"]:
            cur["description"] = (cur["description"] + " " + r["text"]).strip()
            cur["box"] = _union(cur["box"], r)
        elif r["role"] == "heading":
            cur = None
    for it in items:
        it.pop("_open", None)
        if it["name"] == "":
            it["name"] = it.pop("price_text", "")
    return [it for it in items if it["name"]]


def _union(box, r):
    x1 = min(box["x"], r["x"])
    y1 = min(box["y"], r["y"])
    x2 = max(box["x"] + box["w"], r["x"] + r["w"])
    y2 = max(box["y"] + box["h"], r["y"] + r["h"])
    return {"x": x1, "y": y1, "w": x2 - x1, "h": y2 - y1}


def find_photos(image, boxes=(), min_area=0.02, max_area=0.45, max_photos=40):
    """Rectangles that look like product photos: colour-rich blocks with
    structure inside, that hold no recognised text on top of them.

    Returns [{x, y, w, h}] in image pixels, top to bottom.
    """
    import cv2
    import numpy as np
    h, w = image.shape[:2]
    small = cv2.resize(image, (max(1, w // 4), max(1, h // 4)))
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY) if small.ndim == 3 else small
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV) if small.ndim == 3 else None
    lap = cv2.convertScaleAbs(cv2.Laplacian(gray, cv2.CV_16S, ksize=3))
    # photo: has detail AND colour; app background is flat and near-white/grey
    detail = (lap > 18).astype(np.uint8)
    if hsv is not None:
        colour = (hsv[:, :, 1] > 40).astype(np.uint8)
        mask = ((detail | colour) * 255).astype(np.uint8)
    else:
        mask = (detail * 255).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    total = float(w * h)
    out = []
    scale = 4.0
    for i in range(1, n):
        x, y, bw, bh, area = stats[i]
        bx, by, bw, bh = x * scale, y * scale, bw * scale, bh * scale
        frac = (bw * bh) / total
        if frac < min_area or frac > max_area:
            continue
        if bw < 40 or bh < 40:
            continue
        aspect = bw / float(bh)
        if aspect < 0.45 or aspect > 2.6:
            continue
        # a block mostly covered by text boxes is a text panel, not a photo
        covered = 0.0
        for b in boxes:
            ix1 = max(bx, b["x"]); iy1 = max(by, b["y"])
            ix2 = min(bx + bw, b["x"] + b.get("w", 0)); iy2 = min(by + bh, b["y"] + b.get("h", 0))
            if ix2 > ix1 and iy2 > iy1:
                covered += (ix2 - ix1) * (iy2 - iy1)
        if covered > 0.25 * bw * bh:
            continue
        out.append({"x": int(bx), "y": int(by), "w": int(bw), "h": int(bh)})
    out.sort(key=lambda p: (p["y"], p["x"]))
    return out[:max_photos]


def extract(frame, min_confidence=0.3, photos=True, text=None):
    """Everything on one screen, structured.

    `text` lets the caller pass boxes it already has (driver.text()); without
    it the frame's own pixels are NOT OCRed here (this module is the shape,
    the OCR belongs to the backend).
    """
    boxes = text if text is not None else []
    rows = read_rows(boxes)
    items = build_items(rows)
    pics = find_photos(frame.image, boxes) if photos and frame.image is not None else []
    for it in items:
        # the photo nearest to the right of the item's box, same band
        best = None
        for p in pics:
            if p["y"] > it["box"]["y"] + it["box"]["h"] * 1.5 or p["y"] + p["h"] < it["box"]["y"]:
                continue
            d = abs((p["y"] + p["h"] / 2) - (it["box"]["y"] + it["box"]["h"] / 2))
            if best is None or d < best[0]:
                best = (d, p)
        if best:
            it["photo"] = best[1]
    size = ({"w": frame.size[0], "h": frame.size[1]}
            if getattr(frame, "image", None) is not None else
            {"w": (frame.bounds or {}).get("w", 0), "h": (frame.bounds or {}).get("h", 0)})
    return {"size": size,
            "rows": [{k: r[k] for k in ("text", "role", "price")} | 
                     {"box": {k: r[k] for k in ("x", "y", "w", "h")}} for r in rows],
            "items": items, "photos": pics}


def save(extracted, directory, image, prefix="screen"):
    """Write the photos as PNG files beside the JSON, and return paths taken
    out of the items (each item keeps its photo's file)."""
    import cv2
    paths = []
    for i, p in enumerate(extracted.get("photos", [])):
        crop = image[p["y"]:p["y"] + p["h"], p["x"]:p["x"] + p["w"]]
        if crop.size == 0:
            continue
        path = f"{directory}/{prefix}_foto_{len(paths) + 1:02d}.png"
        cv2.imwrite(path, crop)
        p["file"] = path
        paths.append(path)
    for it in extracted.get("items", []):
        ph = it.get("photo")
        if ph and ph.get("file"):
            it["photo_file"] = ph["file"]
    return paths


def signature(rows_or_items):
    """A hash of what is on screen, so the walk stops when nothing new comes."""
    if rows_or_items and isinstance(rows_or_items[0], dict) and "text" in rows_or_items[0]:
        # noise (status-bar clock, ratings) changes on its own and would keep
        # a finished walk scrolling until `screens` runs out
        texts = [r["text"].strip().lower() for r in rows_or_items
                 if r.get("role") != "noise"]
    else:
        texts = [(i.get("name", "") + " " + str(i.get("price", ""))).strip().lower()
                 for i in rows_or_items]
    return hashlib.sha1("|".join(texts).encode()).hexdigest()


def _local_boxes(frame, boxes):
    """Device-space boxes into the frame's pixel space (Retina halves etc).

    With no picture on the frame (text-only drivers, tests) the boxes are
    already in the only space there is and are returned unchanged."""
    b = frame.bounds or {}
    if getattr(frame, "image", None) is None:
        return list(boxes)
    iw, ih = frame.size
    sx = (iw / b["w"]) if b.get("w") else 1.0
    sy = (ih / b["h"]) if b.get("h") else 1.0
    bx, by = b.get("x", 0), b.get("y", 0)
    return [{"text": o.get("text", ""),
             "x": (o.get("x", 0) - bx) * sx, "y": (o.get("y", 0) - by) * sy,
             "w": o.get("w", 0) * sx, "h": o.get("h", 0) * sy,
             "confidence": o.get("confidence", 1.0)}
            for o in boxes]


NAME_NOISE = re.compile(r"\s+")
DIGITS = re.compile(r"[^0-9a-z]+")


def normalise(name):
    """A product name reduced to a comparison key.

    Accents, sizes and punctuation go; what is left is what two stores must
    share for their rows to be the same product ("X-Bacon 200g" ==
    "x bacon 200 g")."""
    import unicodedata
    t = unicodedata.normalize("NFKD", (name or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = DIGITS.sub(" ", t)
    t = re.sub(r"(?<=\d)(?=[a-z])|(?<=[a-z])(?=\d)", " ", t)
    return NAME_NOISE.sub(" ", t).strip()


def compare(stores, name_key=normalise):
    """Compare the same item across stores.

    `stores` is {label: extracted-or-walk-result}. Rows are matched by their
    normalised name, so a menu read from iFood and the same menu read from
    99Food line up. Returns {items: [{name, prices: {store: price},
    cheapest, dearest, spread}], missing: {store: [names]}}.

    Prices are whatever each store's screen showed; unresolved (None) prices
    are left out of the comparison instead of being invented.
    """
    table = {}
    for store, doc in stores.items():
        for it in (doc.get("items") or []):
            if it.get("price") is None:
                continue
            key = name_key(it.get("name", ""))
            if not key:
                continue
            row = table.setdefault(key, {"name": it.get("name", ""), "prices": {}})
            row["prices"][store] = it["price"]
    items = []
    for key, row in table.items():
        prices = row["prices"]
        if len(prices) < 1:
            continue
        values = list(prices.values())
        items.append({"key": key, "name": row["name"], "prices": dict(prices),
                      "cheapest": min(values), "dearest": max(values),
                      "spread": round(max(values) - min(values), 2),
                      "stores": len(prices)})
    items.sort(key=lambda r: (-r["stores"], -r["spread"], r["name"]))
    all_keys = {name_key(it.get("name", "")) for doc in stores.values()
                for it in (doc.get("items") or []) if it.get("price") is not None}
    missing = {}
    for store, doc in stores.items():
        mine = {name_key(it.get("name", "")) for it in (doc.get("items") or [])}
        gap = [k for k in all_keys - mine if k]
        if gap:
            missing[store] = sorted(gap)
    return {"items": items, "missing": missing}


def merge(*docs):
    """Several walk results of ONE store into one document, repeats dropped."""
    items, seen, photos = [], set(), []
    for d in docs:
        for it in d.get("items") or []:
            key = (it.get("name", "").strip().lower(), it.get("price"))
            if key in seen:
                continue
            seen.add(key)
            items.append(it)
        for p in d.get("photos") or []:
            if p not in photos:
                photos.append(p)
    return {"items": items, "photos": photos}


def write_document(doc, path):
    """Save an extracted menu as JSON (UTF-8) and return the path."""
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    return path


def walk(driver, scroll_fn, screens=8, overlap=0.25, photos=True, settle=0.6,
         sleep=time.sleep, min_confidence=0.3, directory=None, image_writer=None):
    """Walk a list once: capture, extract, scroll, drop repeats.

    `scroll_fn(amount_px, frame)` scrolls the content up by that many device
    pixels (helpers.scroll with a computed amount, in production). Each screen
    is captured, text read from driver.text() (tree on Android, one OCR batch on
    the iPhone), rows parsed, items de-duplicated by name + price. Scrolling
    overlaps by `overlap` of the screen so nothing falls between screens.
    Stops after `screens`, or when a scroll changes nothing at all.
    """
    items_out = []
    seen = set()
    last_sig = None
    same = 0
    frames = 0
    for n in range(screens):
        frame = driver.grab()
        frames += 1
        boxes = _local_boxes(frame, driver.text(min_confidence=min_confidence))
        ex = extract(frame, photos=photos, text=boxes)
        if directory and image_writer:
            image_writer(ex, frame, directory)
        sig = signature(ex["rows"])
        same = same + 1 if sig == last_sig else 0
        last_sig = sig
        for it in ex["items"]:
            key = (normalise(it["name"]), it["price"])
            if key in seen:
                continue
            seen.add(key)
            items_out.append(it)
        if same >= 1 or n + 1 == screens:
            break
        h = (frame.bounds or {}).get("h") or frame.size[1]
        scroll_fn(int(h * (1 - overlap)), frame)
        sleep(settle)
        # if the scroll did nothing (bottom of list), the next capture repeats
        # this one and the signature check ends the walk above.
    return {"items": items_out, "screens": frames}
