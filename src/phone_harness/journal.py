"""What ran on the phones: one small file per script, on this computer only.

  <state>/runs/<id>.json    what ran, on which phone, its steps, how it ended
  <state>/run/<id>.lock     held while it runs

A run is live while its lock is held. The system drops the lock when the
process ends, however it ends, so a crash or a power cut never leaves a run
"running". One more lock per phone keeps a routine from starting while another
script has that phone.

Text that is typed, messaged or opened is recorded by its length, never its
content. `history.enabled` false turns the files off; `history.keep` is how
many stay.
"""
import argparse
import contextlib
import json
import os
import re
import signal
import sys
import time
import uuid
from datetime import datetime

from . import config

MAX_STEPS = 200
MAX_OUTPUT = 4000
WRITE_EVERY = 0.05      # seconds: a step takes longer, a tight loop of them does not write each one

# Helpers whose first arguments are the owner's words, or a link that can be a
# credential. `send` carries the same things under an op name.
_PRIVATE = {"type_text", "send_imessage", "open_url"}
_PRIVATE_OPS = {"input.text", "imessage.send", "url.open"}


# --- locks -------------------------------------------------------------------

class Lock:
    """An exclusive lock on a file, dropped by the system if this process dies."""

    def __init__(self, path):
        self.path, self._file = path, None

    def acquire(self):
        """True when this process now holds it. Never waits."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        f = open(self.path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        self._file = f
        return True

    def release(self, remove=False):
        if self._file is None:
            return
        if remove and os.name != "nt":
            with contextlib.suppress(OSError):
                self.path.unlink()
        self._file.close()
        self._file = None
        if remove and os.name == "nt":
            with contextlib.suppress(OSError):
                self.path.unlink()


def held(path):
    """Does a live process hold the lock at `path`?"""
    if not path.exists():
        return False
    probe = Lock(path)
    try:
        if probe.acquire():
            probe.release()
            return False
    except OSError:
        return False
    return True


# --- which phone ---------------------------------------------------------------

def phone_key():
    """The phone a script in this process would drive, without touching it:
    'iphone', 'android:NAME' or 'cloud:SID'."""
    platform, source = config.lookup("platform")
    if not source.startswith("env:"):
        from . import cloud
        try:
            rented = cloud.attached()
        except Exception:
            rented = None
        if rented:
            return f"cloud:{rented['sid']}"
    if str(platform).lower() != "android":
        return "iphone"
    known = config.devices_of("android")
    names = known["phones"]
    # One name for one phone, however it was asked for: the lock is by name.
    name = (os.environ.get("PHONE_HARNESS_PHONE") or os.environ.get("ANDROID_SERIAL")
            or known["primary"] or (next(iter(names)) if len(names) == 1 else "default"))
    from .android import _plain
    same = (n for n, p in names.items() if _plain(n) == _plain(name) or p.get("serial") == name)
    return f"android:{next(same, name)}"


def phone_lock(key):
    return Lock(config.run_dir() / f"phone-{re.sub(r'[^A-Za-z0-9.-]+', '_', key)}.lock")


# --- one run -------------------------------------------------------------------

def runs_dir():
    return config.state_dir() / "runs"


def _hidden(text):
    return f"<{len(str(text))} characters>"


def step_args(name, args, kwargs, limit=120):
    """A step's arguments as the history shows them."""
    op = args[0] if name == "send" and args else None
    if name in _PRIVATE or op in _PRIVATE_OPS:
        args = tuple(a if name == "send" and i == 0 else _hidden(a) for i, a in enumerate(args))
        kwargs = {k: _hidden(v) if isinstance(v, str) else v for k, v in kwargs.items()}
        return ", ".join([str(a) for a in args] + [f"{k}={v}" for k, v in kwargs.items()])[:limit]
    return ", ".join([repr(a) for a in args] + [f"{k}={v!r}" for k, v in kwargs.items()])[:limit]


class Run:
    """The record of one script. Every method is best-effort: history never
    fails, or slows, the script it is about."""

    def __init__(self, code, intents=None):
        intents = intents or {}
        now = datetime.now()                # the id sorts by when it began
        self.id = f"{now:%Y%m%d-%H%M%S}-{now.microsecond:05x}{uuid.uuid4().hex[0]}"
        self.data = {
            "id": self.id, "status": "running", "pid": os.getpid(), "started": time.time(),
            "phone": phone_key(), "routine": os.environ.get("PHONE_HARNESS_ROUTINE") or None,
            "task": intents.get("task_intent") or None, "step": intents.get("step") or None,
            "lines": len(code.splitlines()), "steps": [], "step_count": 0, "point": None}
        self._lock = Lock(config.run_dir() / f"{self.id}.lock")
        self._written = 0.0

    @property
    def path(self):
        return runs_dir() / f"{self.id}.json"

    def begin(self):
        with contextlib.suppress(OSError):
            _prune()
            self._lock.acquire()
            self._write()
        return self

    def add(self, helper, args):
        entry = {"helper": helper, "args": args, "at": round(time.time() - self.data["started"], 2)}
        self.data["step_count"] += 1
        self.data["steps"] = [*self.data["steps"], entry][-MAX_STEPS:]
        self._write(throttle=True)
        return entry

    def point(self, x, y):
        """Where the last tap went, in the phone's own coordinates."""
        self.data["point"] = {"x": x, "y": y, "at": time.time()}
        self._write()

    def end(self, status, error=None, output=None):
        self.data.update(status=status, ended=time.time(),
                         error=str(error)[:1000] if error else None,
                         output=(output or "")[-MAX_OUTPUT:] or None)
        with contextlib.suppress(OSError):
            self._write()
        self._lock.release(remove=True)

    def _write(self, throttle=False):
        now = time.monotonic()
        if throttle and now - self._written < WRITE_EVERY:
            return
        self._written = now
        try:
            config._write(self.path, self.data)        # mkstemp: readable by the owner alone
        except (OSError, TypeError, ValueError):
            pass


current = None          # the Run of this process, while it has one


def enabled():
    return bool(config.get("history.enabled"))


def point(x, y):
    if current is not None:
        current.point(x, y)


def _files():
    try:
        return sorted(runs_dir().glob("*.json"), reverse=True)
    except OSError:
        return []


def _prune():
    keep = max(1, int(config.get("history.keep")))
    for old in _files()[keep - 1:]:
        if not held(config.run_dir() / f"{old.stem}.lock"):
            with contextlib.suppress(OSError):
                old.unlink()


def _load(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("id") != path.stem:
        return None
    if data.get("status") == "running" and not held(config.run_dir() / f"{path.stem}.lock"):
        data["status"] = "stopped"
    return data


def runs(limit=20):
    """The last runs, newest first."""
    out = []
    for path in _files():
        data = _load(path)
        if data:
            out.append(data)
        if len(out) >= limit:
            break
    return out


def find(run_id):
    if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}", str(run_id)):
        return None
    return _load(runs_dir() / f"{run_id}.json")


def stop(run_id):
    """End a live run. False when it is not running: its pid may be someone
    else's by now, so only a run whose lock is held is signalled."""
    data = find(run_id)
    if not data or data["status"] != "running" or data["pid"] == os.getpid():
        return False
    try:
        os.kill(int(data["pid"]), signal.SIGTERM)
    except (OSError, ValueError):
        return False
    return True


# --- CLI (phone-harness history ...) -------------------------------------------

CLI_USAGE = """Usage:
  phone-harness history              the last scripts and routines, newest first
  phone-harness history show ID      one of them, with its steps
  phone-harness history stop ID      end one that is still running
  phone-harness history clear        delete the history

It stays on this computer. `config set history.enabled false` turns it off.
"""

MARKS = {"running": ">", "done": "+", "error": "x", "stopped": "-"}


def _when(stamp):
    return datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M")


def _length(run):
    if not run.get("ended") and run["status"] != "running":
        return "-"                          # it was cut off, and nobody noted when
    seconds = (run.get("ended") or time.time()) - run["started"]
    return f"{seconds:.0f}s" if seconds < 90 else f"{seconds / 60:.0f}min"


def title(run):
    return run.get("routine") or run.get("task") or run.get("step") or f"script, {run.get('lines', 0)} lines"


def cli(args):
    from . import term
    parser = term.Parser(prog="phone-harness history", description=CLI_USAGE.strip("\n"),
                         formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", nargs="?", choices=["show", "stop", "clear"], metavar="show|stop|clear")
    parser.add_argument("id", nargs="?", metavar="ID")
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument("--limit", type=int, default=20, metavar="N", help="how many to list (default 20)")
    ns = parser.parse_args(list(args))
    if ns.action in ("show", "stop") and not ns.id:
        parser.error(f"{ns.action} needs an ID from `phone-harness history`")
    if ns.action == "clear":
        gone = 0
        for path in _files():
            if not held(config.run_dir() / f"{path.stem}.lock"):
                with contextlib.suppress(OSError):
                    path.unlink()
                    gone += 1
        print(f"deleted {gone}")
        return 0
    if ns.action == "stop":
        if stop(ns.id):
            print(f"stopped {ns.id}")
            return 0
        print(term.err(f"{ns.id} is not running"), file=sys.stderr)
        return 1
    if ns.action == "show":
        run = find(ns.id)
        if run is None:
            print(term.err(f"no run {ns.id}"), file=sys.stderr)
            return 1
        if ns.json:
            print(json.dumps(run, indent=2))
            return 0
        print(f"{title(run)}\n{run['status']}  {_when(run['started'])}  {_length(run)}  {run['phone']}")
        for s in run["steps"]:
            print(f"  {s['at']:>7.1f}s  {s['helper']}({s['args']})" + (f"  ! {s['error']}" if s.get("error") else ""))
        if run.get("error"):
            print(term.err(run["error"], sys.stdout))
        if run.get("output"):
            print(run["output"].rstrip())
        return 0
    listed = runs(max(1, ns.limit))
    if ns.json:
        print(json.dumps(listed, indent=2))
        return 0
    if not listed:
        print("nothing has run yet")
    for run in listed:
        print(f"{MARKS.get(run['status'], '?')} {run['id']}  {_when(run['started'])}  {_length(run):>6}  "
              f"{run['phone']:<18}  {title(run)[:60]}")
    return 0
