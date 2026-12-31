#!/usr/bin/env python3
"""An `adb` with pretend Android phones behind it, for tests that go through the
whole of phone-harness.

FAKE_ADB_DIR holds everything: phones.json is {adb id: model}, and each phone
has a folder with screen.json, the list of [text, x, y, w, h] it shows (or a
name of one in SCREENS), and calls.log, one line per command it was sent. A tap
on a text that names a screen in SCREENS goes there.
"""
import json
import os
import re
import struct
import sys
import time
import zlib
from pathlib import Path
from xml.sax.saxutils import quoteattr

W, H = 1080, 2400
ROOT = Path(os.environ["FAKE_ADB_DIR"])
SCREENS = {
    "Início": [["Configurações", 270, 600, 400, 90], ["Mensagens", 800, 600, 400, 90]],
    "Configurações": [["Rede e internet", 400, 500, 700, 90], ["Bateria", 400, 700, 700, 90]],
    "Mensagens": [["Nova conversa", 400, 500, 700, 90], ["Enviar", 900, 2200, 200, 90]],
    "Enviar": [["Mensagem enviada", 540, 1200, 700, 90]],
    "captcha": [["Confirme que você não é um robô", 540, 1000, 800, 90], ["Continuar", 540, 1300, 400, 90]],
}


def shown(folder):
    try:
        screen = json.loads((folder / "screen.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        screen = "Início"
    return SCREENS[screen] if isinstance(screen, str) else screen


def show(folder, screen):
    (folder / "screen.json").write_text(json.dumps(screen), encoding="utf-8")


def png(boxes):
    """A small picture of the boxes, at an eighth of the screen's size."""
    w, h = W // 8, H // 8
    rows = [bytearray([236, 243, 247] * w) for _ in range(h)]
    for _, x, y, bw, bh in boxes:
        for row in rows[max(0, (y - bh // 2) // 8):(y + bh // 2) // 8]:
            left, right = max(0, (x - bw // 2) // 8), min(w, (x + bw // 2) // 8)
            row[3 * left:3 * right] = bytes([11, 114, 133] * (right - left))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(b"\0" + bytes(r) for r in rows))) + chunk(b"IEND", b""))


def xml(boxes):
    nodes = "".join(
        f'<node index="{i}" text={quoteattr(text)} resource-id="" class="android.widget.TextView" package="fake" '
        f'content-desc="" clickable="true" enabled="true" '
        f'bounds="[{x - w // 2},{y - h // 2}][{x + w // 2},{y + h // 2}]" />'
        for i, (text, x, y, w, h) in enumerate(boxes))
    return f"<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation=\"0\">{nodes}</hierarchy>"


def shell(folder, model, serial, command):
    tap = re.fullmatch(r"input tap (\d+) (\d+)", command)
    if tap:
        x, y = map(int, tap.groups())
        for text, bx, by, w, h in shown(folder):
            if abs(x - bx) <= w / 2 and abs(y - by) <= h / 2 and text in SCREENS:
                show(folder, text)
    elif "KEYCODE_HOME" in command:
        show(folder, "Início")
    elif "mWakefulness" in command:
        return "mWakefulness=Awake\nisKeyguardShowing=false\n"
    elif command == "dumpsys window displays":
        return f"  Display: mDisplayId=0\n    init={W}x{H} 420dpi cur={W}x{H} app={W}x{H}\n"
    elif command == "screencap | md5sum":
        import hashlib
        return hashlib.md5(png(shown(folder))).hexdigest() + "  -\n"
    elif "uiautomator" in command:
        return xml(shown(folder))
    elif command.startswith("getprop"):
        return {"ro.serialno": serial, "ro.product.model": model}.get(command.split()[1], "") + "\n"
    elif command.startswith("pm list packages"):
        return "package:com.android.settings\npackage:com.google.android.apps.messaging\n"
    elif command.startswith("cmd package resolve-activity"):
        return f"priority=0\n{command.split()[-1]}/.Main\n"
    elif command.startswith("am start"):
        show(folder, "Configurações" if "settings" in command else "Mensagens")
    return ""


def main(args):
    phones = json.loads((ROOT / "phones.json").read_text())
    serial = os.environ.get("ANDROID_SERIAL")
    if args[:1] == ["-s"]:
        serial, args = args[1], args[2:]
    if args[0] == "devices":
        print("List of devices attached\n" + "\n".join(f"{adb_id}\tdevice" for adb_id in phones))
        return 0
    if args[0] == "mdns":
        return 0
    if serial is None and len(phones) == 1:
        serial = next(iter(phones))
    if serial not in phones:
        print("error: more than one device/emulator" if serial is None else f"error: device '{serial}' not found",
              file=sys.stderr)
        return 1
    folder = ROOT / serial
    folder.mkdir(exist_ok=True)
    command = " ".join(args[1:])
    with open(folder / "calls.log", "a", encoding="utf-8") as f:
        f.write(f"{time.time():.3f} {command}\n")
    if args[0] == "exec-out" and command.startswith("screencap"):
        picture = folder / "screen.png"
        sys.stdout.buffer.write(picture.read_bytes() if picture.exists() else png(shown(folder)))
        return 0
    out = shell(folder, phones[serial], serial, command)
    sys.stdout.buffer.write(out.encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
