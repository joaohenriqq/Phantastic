"""The panel: phones, routines and history in a browser window on this computer.

One small HTTP server on 127.0.0.1. Whoever holds its key controls the phones,
so every request needs it: the page gets it as a cookie from the link this
command opens, a script sends `Authorization: Bearer KEY`. A key lasts as long
as the panel is open. The Host and Origin checks keep a web page in the same
browser from reaching it by any other name.

The same address is the local API, for scripts in any language:

  GET  /api/state                                 phones, routines, runs, alerts
  GET  /api/screen?phone=ID                       the screen, as a PNG
  POST /api/tap      {phone, x, y}                fractions of the screen, 0 to 1
  POST /api/press    {phone, x, y}                a long press
  POST /api/drag     {phone, x1, y1, x2, y2}
  POST /api/key      {phone, key}                 home, back, recents, enter, delete
  POST /api/text     {phone, text}
  POST /api/routine  {name, action}               run, on, off, remove
  POST /api/schedule {name, at, days, every}
  POST /api/stop     {run}
  POST /api/alerts   {id}                         close one, or all without an id
  POST /api/language {language}

It can run a saved routine but not save a new script: that stays with the
command line. The panel also keeps the routines' time while it is open.
"""
import argparse
import hmac
import json
import os
import secrets
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources

from . import alerts, config, journal, routines, term

MAX_BODY = 64 * 1024
KEYS = {"home": ("nav.home", {}), "back": ("nav.back", {}), "recents": ("nav.recents", {}),
        "enter": ("input.keys", {"combo": "enter"}), "delete": ("input.keys", {"combo": "delete"})}


class NoPhone(RuntimeError):
    """That phone is not there."""


class Phones:
    """The phones this computer can reach. Each is driven by one thread of its
    own: calls to a phone never overlap, and never hold up another's."""

    def __init__(self):
        self._lock = threading.Lock()
        self._lines = {}                 # id -> (executor, {"backend": ...})
        self._labels = {}                # adb id -> its remembered name
        self._list, self._listed = [], 0.0

    def list(self):
        """[{id, name, kind, state}], at most three seconds old."""
        with self._lock:
            if time.monotonic() - self._listed > 3:
                self._list, self._listed = [*self._cloud(), *self._iphone(), *self._androids()], time.monotonic()
            return [dict(p) for p in self._list]

    def _cloud(self):
        from . import cloud
        try:
            rented = cloud.attached()
        except Exception:
            return []
        if not rented:
            return []
        return [{"id": f"cloud:{rented['sid']}", "kind": "cloud", "state": "ready",
                 "name": rented.get("label") or f"Cloud {rented.get('platform') or 'phone'}"}]

    def _iphone(self):
        if sys.platform != "darwin" and config.get("platform") != "ios":
            return []
        state = "ready"
        if sys.platform == "darwin":
            # Asked for a screen it does not have, the mirror would come to the
            # front every second to look for one.
            from .ios import _load_transport
            try:
                state = "ready" if _load_transport()[0].find_window() else "offline"
            except Exception:
                state = "offline"
        return [{"id": "iphone", "kind": "iphone", "name": "iPhone", "state": state}]

    def _androids(self):
        from . import android
        try:
            attached = android._attached()
        except (OSError, RuntimeError):
            attached = []
        out, seen = [], set()
        for adb_id, state, _ in attached:
            if state == "device" and adb_id not in self._labels:
                # Remembered as any script would, so it has one name everywhere.
                try:
                    self._labels[adb_id] = android._remember(
                        android._load(), android._prop(adb_id, "ro.serialno"),
                        android._prop(adb_id, "ro.product.model"))
                except RuntimeError:
                    continue                # it left, or is still starting
            name = self._labels.get(adb_id, adb_id)
            if name in seen:                # one phone, listed by address and by mDNS name
                continue
            seen.add(name)
            out.append({"id": f"android:{name}", "kind": "android", "name": name, "adb": adb_id,
                        "state": "ready" if state == "device" else state})
        out += [{"id": f"android:{name}", "kind": "android", "name": name, "state": "offline"}
                for name in config.devices_of("android")["phones"] if name not in seen]
        return out

    def place(self, key):
        """The listed id for the phone a run named, which may be `default` or an adb id."""
        phones = self.list()
        if any(p["id"] == key for p in phones) or not key.startswith("android:"):
            return key
        from .android import _plain
        wanted = key.partition(":")[2]
        for p in phones:
            if p["kind"] == "android" and (
                    p.get("adb") == wanted or _plain(p["name"]) == _plain(wanted)
                    or (wanted == "default" and p["state"] == "ready")):
                return p["id"]
        return key

    def _connect(self, phone):
        from . import transport
        if phone["kind"] == "iphone":
            return transport.connect("ios")
        if phone["kind"] == "android":
            return transport.connect("android", serial=phone["adb"])
        from . import cloud
        rented = cloud.attached()
        if not rented:
            raise NoPhone("the cloud phone has ended")
        if rented["link"]["kind"] == "control":
            return transport.connect()
        return transport.connect("android", serial=cloud.ensure_connected(rented))

    def use(self, phone_id, work, timeout=30):
        """`work(backend)` on that phone's own thread."""
        phone = next((p for p in self.list() if p["id"] == phone_id), None)
        if phone is None or phone["state"] == "offline":
            raise NoPhone("this phone is not connected")
        with self._lock:
            # A phone that came back at another address is a new connection.
            line_key = (phone_id, phone.get("adb"))
            pool, held = self._lines.setdefault(
                line_key, (ThreadPoolExecutor(1, thread_name_prefix="phone"), {}))

        def job():
            if "backend" not in held:
                held["backend"] = self._connect(phone)
            return work(held["backend"])
        return pool.submit(job).result(timeout)


def _capture(backend):
    import tempfile
    fd, path = tempfile.mkstemp(prefix="phone-panel-", suffix=".png")
    os.close(fd)
    try:
        _, bounds = backend.send("screen.capture", path=path)
        with open(path, "rb") as f:
            return f.read(), bounds, [op for op in ("nav.back", "nav.recents") if backend.supports(op)]
    finally:
        os.unlink(path)


def _fraction(value):
    value = float(value)
    if not 0 <= value <= 1:
        raise ValueError("a position is a fraction of the screen, 0 to 1")
    return value


class Panel(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"       # on Windows it would share a port in use

    def __init__(self, port, phones=None, scheduler=None):
        super().__init__(("127.0.0.1", port), Handler)
        self.key = secrets.token_urlsafe(24)
        self.phones = phones or Phones()
        self.scheduler = scheduler or routines.Scheduler()

    @property
    def port(self):
        return self.server_address[1]

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/?k={self.key}"

    # --- what the page shows ---------------------------------------------------

    def state(self):
        runs = []
        for run in journal.runs(25):
            point = run.get("point")
            runs.append({**{k: run.get(k) for k in ("id", "status", "started", "ended", "routine", "task", "step",
                                                    "lines", "step_count", "error", "output")},
                         "phone": self.phones.place(run["phone"]), "steps": run["steps"][-12:], "point": point})
        saved = [{**{k: r.get(k) for k in ("name", "at", "days", "every", "phone", "enabled")},
                  "next": routines.next_time(r)} for r in routines.every_routine()]
        return {"phones": [{k: p[k] for k in ("id", "kind", "name", "state")} for p in self.phones.list()],
                "routines": saved, "runs": runs, "alerts": [a for a in alerts.recent() if a.get("open")][:5],
                "keeping_time": self.scheduler.keeping_time, "language": alerts.language(), "now": time.time()}

    # --- what it can do ---------------------------------------------------------

    def act(self, what, body):
        """One POST. Returns what to answer; raises ValueError, KeyError or NoPhone."""
        if what in ("tap", "press"):
            x, y = _fraction(body["x"]), _fraction(body["y"])

            def work(phone):
                b = phone.send("screen.require")
                phone.send(f"input.{what}", x=b["x"] + x * b["w"], y=b["y"] + y * b["h"],
                           **({"duration": 0.8} if what == "press" else {}))
        elif what == "drag":
            x1, y1, x2, y2 = (_fraction(body[k]) for k in ("x1", "y1", "x2", "y2"))

            def work(phone):
                b = phone.send("screen.require")
                if abs(y2 - y1) >= abs(x2 - x1):
                    # iPhone Mirroring drops a vertical touch-drag; a scroll moves every phone.
                    phone.send("input.scroll", x=b["x"] + b["w"] * (x1 + x2) / 2,
                               y=b["y"] + b["h"] * (y1 + y2) / 2, dx=0, dy=int((y2 - y1) * b["h"]))
                else:
                    phone.send("input.drag", x1=b["x"] + x1 * b["w"], y1=b["y"] + y1 * b["h"],
                               x2=b["x"] + x2 * b["w"], y2=b["y"] + y2 * b["h"], duration=0.12, steps=6)
        elif what == "key":
            op, kw = KEYS[body["key"]]

            def work(phone):
                phone.send(op, **kw)
        elif what == "text":
            text = str(body["text"])

            def work(phone):
                phone.send("input.text", s=text, delay=0.03, keystrokes=False)
        elif what == "routine":
            return self._routine(str(body["name"]), body["action"])
        elif what == "schedule":
            at, every = routines.parse_times(str(body.get("at") or "")), body.get("every")
            if at and every:
                raise ValueError("choose times of day or a repeat, not both")
            routines.update(str(body["name"]), at=at, days=routines.parse_days(str(body.get("days") or "")),
                            every=routines.parse_every(every) if every else None)
            return {}
        elif what == "stop":
            return {"stopped": journal.stop(str(body["run"]))}
        elif what == "alerts":
            alerts.resolve(body.get("id"))
            return {}
        elif what == "language":
            if body["language"] not in ("en", "pt", "es"):
                raise ValueError("language is en, pt or es")
            config.set("language", body["language"])
            return {}
        else:
            raise LookupError(what)
        self.phones.use(str(body["phone"]), work)
        return {}

    def _routine(self, name, action):
        if action == "run":
            if routines.load(name) is None:
                raise KeyError(name)
            return {"started": self.scheduler.start_now(name)}
        if action in ("on", "off"):
            routines.update(name, enabled=action == "on")
        elif action == "remove":
            routines.remove(name)
        else:
            raise ValueError("action is run, on, off or remove")
        return {}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "phone-harness"
    sys_version = ""
    timeout = 60

    def log_message(self, *_):
        pass

    def _answer(self, code, body=b"", kind="application/json", headers=()):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _refuse(self, code, message):
        self.close_connection = True            # a body may be left unread
        self._answer(code, {"error": message}, headers=[("Connection", "close")])

    @property
    def _cookie(self):
        return f"phone_harness_{self.server.port}"

    def _own_host(self):
        return self.headers.get("Host") in (f"127.0.0.1:{self.server.port}", f"localhost:{self.server.port}")

    def _allowed(self):
        """'key' for a script with the key, 'page' for the panel's own page, else None."""
        def right(given):
            return hmac.compare_digest(given.encode("utf-8", "replace"), self.server.key.encode())
        scheme, _, given = (self.headers.get("Authorization") or "").partition(" ")
        if scheme.lower() == "bearer" and right(given.strip()):
            return "key"
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, given = part.strip().partition("=")
            if name == self._cookie and right(given):
                return "page"
        return None

    def do_GET(self):
        if not self._own_host():
            return self._refuse(403, "wrong host")
        url = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(url.query))
        if url.path == "/" and hmac.compare_digest(query.get("k", "").encode(), self.server.key.encode()):
            return self._answer(303, headers=[
                ("Location", "/"),
                ("Set-Cookie", f"{self._cookie}={self.server.key}; Path=/; HttpOnly; SameSite=Strict")])
        if not self._allowed():
            return self._refuse(401, "open the panel with `phone-harness panel`")
        if url.path == "/":
            nonce = secrets.token_urlsafe(12)
            page = (resources.files(__package__) / "panel.html").read_text(encoding="utf-8")
            return self._answer(200, page.replace("{{nonce}}", nonce).encode("utf-8"), "text/html; charset=utf-8", [
                ("Content-Security-Policy",
                 f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; img-src 'self' blob: data:; "
                 "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")])
        if url.path == "/api/state":
            return self._answer(200, self.server.state())
        if url.path == "/api/screen":
            return self._try(lambda: self._screen(query.get("phone", "")))
        return self._refuse(404, "not found")

    def _screen(self, phone_id):
        png, bounds, can = self.server.phones.use(phone_id, _capture)
        self._answer(200, png, "image/png", [
            ("X-Phone-Bounds", json.dumps({k: bounds[k] for k in ("x", "y", "w", "h")})),
            ("X-Phone-Can", ",".join(can))])

    def do_POST(self):
        origin = self.headers.get("Origin")
        if not self._own_host() or (origin and urllib.parse.urlsplit(origin).netloc != self.headers.get("Host")):
            return self._refuse(403, "wrong host")
        who = self._allowed()
        # A form on another site can send a cookie but not this header.
        if not who or (who == "page" and self.headers.get("X-Phone-Harness") != "1"):
            return self._refuse(401, "open the panel with `phone-harness panel`")
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 <= length <= MAX_BODY:
                return self._refuse(413, "too long")
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._refuse(400, "send a JSON object")
        what = self.path.removeprefix("/api/")
        return self._try(lambda: self._answer(200, {"ok": True, **self.server.act(what, body)}))

    def _try(self, work):
        try:
            return work()
        except (BrokenPipeError, ConnectionResetError):
            return None
        except KeyError as e:
            code, message = 404 if self.path == "/api/routine" else 400, f"missing or unknown: {e.args[0]}"
        except LookupError:
            code, message = 404, "not found"
        except (TypeError, ValueError) as e:
            code, message = 400, str(e)
        except NoPhone as e:
            code, message = 409, str(e)
        except FutureTimeout:
            code, message = 504, "the phone did not answer"
        except Exception as e:                  # the phone's own reason: locked, unplugged, in use
            code, message = 502, str(e) or type(e).__name__
        return self._answer(code, {"error": message})


# --- CLI (phone-harness panel) -------------------------------------------------------

CLI_USAGE = """Usage:
  phone-harness panel [--port N] [--no-browser]

Opens the panel in your browser and keeps running until Ctrl-C: live screens,
manual control, routines with their times, history and alerts. It only listens
on this computer. The link it prints is private: whoever has it controls the
phones while the panel is open.
"""


def _note_path():
    return config.run_dir() / "panel.json"


def _already_open():
    """The link of a panel that is open on this computer, or None."""
    note = config._read(_note_path(), {})
    port, key = note.get("port"), note.get("key")
    if not isinstance(port, int) or not isinstance(key, str):
        return None
    ask = urllib.request.Request(f"http://127.0.0.1:{port}/api/state", headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(ask, timeout=5) as r:
            return f"http://127.0.0.1:{port}/?k={key}" if r.status == 200 else None
    except (OSError, ValueError):
        return None


def _open_port(wanted):
    for port in (*range(wanted, wanted + 10), 0):
        try:
            return Panel(port)
        except OSError:
            continue
    raise RuntimeError("no free port on this computer")


def cli(args):
    parser = term.Parser(prog="phone-harness panel", description=CLI_USAGE.strip("\n"),
                         formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=None, metavar="N",
                        help=f"default {config.DEFAULTS['panel']['port']}, or the next free one")
    parser.add_argument("--no-browser", action="store_true", help="print the link instead of opening it")
    ns = parser.parse_args(list(args))
    url = _already_open()
    if url:
        print(f"the panel is already open: {url}")
        if not ns.no_browser:
            webbrowser.open(url)
        return 0
    server = _open_port(ns.port if ns.port is not None else int(config.get("panel.port")))
    config._write(_note_path(), {"port": server.port, "key": server.key})
    server.scheduler.start()
    print(f"panel: {server.url}\nCtrl-C to close it. Routines keep their time while it is open.", flush=True)
    if not ns.no_browser:
        webbrowser.open(server.url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.scheduler.stop()
        server.server_close()
        try:
            _note_path().unlink()
        except OSError:
            pass
    return 0
