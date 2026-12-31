"""Scripts with a name, and a time to run on their own.

A routine is one JSON file in <config>/routines: the script, the phone it is
for, and when. It runs exactly as the same script would by hand, in a process
of its own, except that nobody is watching: the watchdog pauses it on a screen
only the owner may answer (guard.py), it waits for a phone another script has,
and the owner is told when it fails.

Times are kept by whichever of `phone-harness panel` and `phone-harness routine
serve` is open. A time that passed while neither was, or while the computer
slept, is skipped once it is `routines.grace_minutes` old: a 9:00 message must
not go out at 15:00.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta

from . import alerts, config, journal, term
from .guard import fold

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY_NAMES = {
    "mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
    "seg": 0, "ter": 1, "qua": 2, "qui": 3, "sex": 4, "sab": 5, "dom": 6,
    "lun": 0, "mar": 1, "mie": 2, "jue": 3, "vie": 4,
}
TIMEOUT_MINUTES = 30


# --- the files -----------------------------------------------------------------

def folder():
    return config.config_dir() / "routines"


def slug(name):
    """The file name for a routine: "Relatório das 9h" -> "relatorio-das-9h"."""
    out = re.sub(r"[^a-z0-9]+", "-", fold(name)).strip("-")[:60].strip("-")
    if not out:
        raise ValueError("a routine needs a name with letters or numbers in it")
    return out


def _path(name):
    return folder() / f"{slug(name)}.json"


def load(name):
    """The routine called `name`, or None."""
    data = config._read(_path(name), {})
    return data if isinstance(data.get("script"), str) else None


def every_routine():
    """All of them, by name."""
    out = []
    for path in sorted(folder().glob("*.json")) if folder().is_dir() else []:
        data = load(path.stem)
        if data:
            out.append(data)
    return out


def parse_times(text):
    """"9:00, 18h30" -> ["09:00", "18:30"]."""
    times = []
    for word in re.split(r"[,;\s]+", text.strip()):
        if not word:
            continue
        m = re.fullmatch(r"(\d{1,2})(?:[:h](\d{2})?)?", word.lower())
        if not m or int(m[1]) > 23 or int(m[2] or 0) > 59:
            raise ValueError(f"{word!r} is not a time of day, such as 09:00")
        times.append(f"{int(m[1]):02d}:{int(m[2] or 0):02d}")
    return sorted(set(times))


def parse_days(text):
    """"mon,wed" or "seg, qua" or "weekdays" -> ["mon", "wed"]. Empty is every day."""
    text = fold(text)
    if text in ("", "all", "daily", "todos"):
        return []
    if text in ("weekdays", "dias uteis"):
        return list(DAYS[:5])
    found = set()
    for word in re.split(r"[,;\s]+", text):
        if word:
            if word[:3] not in _DAY_NAMES:
                raise ValueError(f"{word!r} is not a day, such as mon")
            found.add(_DAY_NAMES[word[:3]])
    return [DAYS[i] for i in sorted(found)] if len(found) < 7 else []


def parse_every(text):
    """"30m" or "2h" -> minutes."""
    m = re.fullmatch(r"(\d+)\s*(m|min|h)?", str(text).strip().lower())
    minutes = int(m[1]) * (60 if m[2] == "h" else 1) if m else 0
    if not 1 <= minutes <= 7 * 24 * 60:
        raise ValueError(f"{text!r} is not a length of time, such as 30m or 2h")
    return minutes


def save(name, script, *, at=(), days=(), every=None, phone=None, timeout_minutes=TIMEOUT_MINUTES,
         enabled=True):
    """Write a routine, replacing one of the same name. The script is compiled
    first: a typo is an error now, not at nine tomorrow."""
    if not script.strip():
        raise ValueError("the script is empty")
    compile(script, name, "exec")
    if at and every:
        raise ValueError("choose times of day or a repeat, not both")
    data = {"name": " ".join(name.split()), "script": script, "at": list(at), "days": list(days),
            "every": every, "phone": phone, "timeout_minutes": timeout_minutes, "enabled": enabled}
    config._write(_path(name), data)
    _seen(slug(name), time.time())
    return data


def update(name, **changes):
    """Change some of a routine's fields. A new time counts from now."""
    data = load(name)
    if data is None:
        raise KeyError(name)
    data.update(changes)
    config._write(_path(name), data)
    _seen(slug(name), time.time())
    return data


def remove(name):
    try:
        _path(name).unlink()
    except FileNotFoundError:
        raise KeyError(name) from None


# --- when ------------------------------------------------------------------------

_state_lock = threading.Lock()


def _state_path():
    return config.state_dir() / "routines.json"


def _last(key):
    value = config._read(_state_path(), {}).get(key)
    return value if isinstance(value, (int, float)) else 0.0


def _seen(key, stamp):
    """Everything up to `stamp` is dealt with for this routine."""
    with _state_lock:
        data = config._read(_state_path(), {})
        data[key] = stamp
        config._write(_state_path(), data)


def _slots(routine, first, last):
    """The routine's times of day from one date to another, as timestamps."""
    day, out = first, []
    while day <= last:
        if not routine.get("days") or DAYS[day.weekday()] in routine["days"]:
            for at in routine.get("at") or []:
                hour, minute = map(int, at.split(":"))
                out.append(datetime(day.year, day.month, day.day, hour, minute).timestamp())
        day += timedelta(days=1)
    return sorted(out)


def due(routine, now, last):
    """The time this routine should start for, or None. `last` is the time
    already dealt with."""
    if not routine.get("enabled"):
        return None
    if routine.get("every"):
        return now if now - last >= routine["every"] * 60 else None
    today = datetime.fromtimestamp(now).date()
    past = [s for s in _slots(routine, today - timedelta(days=1), today) if last < s <= now]
    if past and now - past[-1] <= 60 * float(config.get("routines.grace_minutes")):
        return past[-1]
    return None


def next_time(routine, now=None):
    """When it runs next, as a timestamp, or None."""
    now = time.time() if now is None else now
    if not routine.get("enabled"):
        return None
    if routine.get("every"):
        return max(now, _last(slug(routine["name"])) + routine["every"] * 60)
    today = datetime.fromtimestamp(now).date()
    return next((s for s in _slots(routine, today, today + timedelta(days=7)) if s > now), None)


# --- running one -------------------------------------------------------------------

def _environment(routine):
    from .run import pin_phone
    env = dict(os.environ)
    if routine.get("phone"):
        pin_phone(routine["phone"], env)
    env["PHONE_HARNESS_ROUTINE"] = routine["name"]
    if config.lookup("guard.mode")[1] == "default":
        env["PHONE_HARNESS_GUARD_MODE"] = "pause"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def run(name, quiet=False):
    """Run a routine now and wait for it. Returns its exit code. `quiet` keeps
    its output off this process's own."""
    routine = load(name)
    if routine is None:
        raise KeyError(name)
    minutes = float(routine.get("timeout_minutes") or TIMEOUT_MINUTES)
    child = subprocess.Popen([sys.executable, "-m", "phone_harness.run"], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE if quiet else None,
                             stderr=subprocess.PIPE if quiet else None, env=_environment(routine))
    try:
        _, err = child.communicate(routine["script"].encode("utf-8"), timeout=60 * minutes)
    except subprocess.TimeoutExpired:
        child.kill()
        child.communicate()
        alerts.send("failed", detail=f"{routine['name']}: still running after {minutes:g} minutes")
        return 1
    except BaseException:
        child.terminate()
        raise
    # A negative code is a signal: someone pressed Stop, and knows.
    if child.returncode > 0:
        said = (err or b"").decode("utf-8", "replace").strip().splitlines()
        alerts.send("failed", detail=f"{routine['name']}" + (f": {said[-1]}" if said else ""))
    return child.returncode


class Scheduler(threading.Thread):
    """Starts routines when they are due, for as long as this process lives.
    Only one runs per computer, whoever starts it."""

    def __init__(self, tick=5.0):
        super().__init__(daemon=True, name="routines")
        self.tick, self._stop_event = tick, threading.Event()
        self._lock = journal.Lock(config.run_dir() / "scheduler.lock")
        self._busy = {}

    @property
    def keeping_time(self):
        """False while another process on this computer is the one doing it."""
        return self._lock._file is not None

    def stop(self):
        self._stop_event.set()

    def run(self):
        try:
            while not self._stop_event.is_set():
                if self.keeping_time or self._lock.acquire():
                    self.check(time.time())
                self._stop_event.wait(self.tick)
        finally:
            self._lock.release()

    def start_now(self, name):
        """Run a routine in the background. False if it is already running here."""
        key = slug(name)
        if key in self._busy and self._busy[key].is_alive():
            return False
        self._busy[key] = threading.Thread(target=self._one, args=(name,), daemon=True)
        self._busy[key].start()
        return True

    def _one(self, name):
        try:
            run(name, quiet=True)
        except KeyError:                    # deleted in the meantime
            pass
        except Exception as e:
            alerts.send("failed", detail=f"{name}: {e}")

    def check(self, now):
        for routine in every_routine():
            key = slug(routine["name"])
            try:
                slot = due(routine, now, _last(key))
            except (KeyError, TypeError, ValueError):       # a hand-edited file that makes no sense
                continue
            if slot is None:
                continue
            _seen(key, slot)
            if not self.start_now(routine["name"]) and not routine.get("every"):
                alerts.send("skipped", detail=f"{routine['name']}: the last one is still running")


# --- CLI (phone-harness routine ...) ---------------------------------------------------

CLI_USAGE = """Usage:
  phone-harness routine                       what is saved, and when each runs next
  phone-harness routine save NAME [WHEN] [--phone NAME] < script.py
        WHEN: --at 09:00,18:30 [--days mon,wed | weekdays], or --every 30m
  phone-harness routine run NAME              run it now
  phone-harness routine show NAME             print its script
  phone-harness routine on|off NAME           start or stop keeping its time
  phone-harness routine remove NAME
  phone-harness routine serve                 keep time until Ctrl-C (the panel does too)

A saved time only counts while `phone-harness panel` or `routine serve` is open.
"""


def when(routine):
    """Its times, in words."""
    if routine.get("every"):
        n = routine["every"]
        return f"every {n // 60}h" if n % 60 == 0 else f"every {n}m"
    if routine.get("at"):
        return ", ".join(routine["at"]) + (" " + ",".join(routine["days"]) if routine.get("days") else " daily")
    return "by hand"


def _parser():
    parser = term.Parser(prog="phone-harness routine", description=CLI_USAGE.strip("\n"),
                         formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=False, metavar="{save,run,show,on,off,remove,serve}")
    p = sub.add_parser("save", help="save the script on stdin", description="Save the script on stdin under a name.")
    p.add_argument("name", metavar="NAME")
    p.add_argument("--at", default="", metavar="TIMES", help="times of day: 09:00 or 09:00,18:30")
    p.add_argument("--days", default="", metavar="DAYS", help="mon,wed or weekdays (default: every day)")
    p.add_argument("--every", metavar="LENGTH", help="repeat: 30m or 2h")
    p.add_argument("--phone", metavar="NAME", help="iphone, or an Android's name (default: the usual phone)")
    p.add_argument("--timeout", type=float, default=TIMEOUT_MINUTES, metavar="MINUTES",
                   help=f"end it after this long (default {TIMEOUT_MINUTES})")
    for cmd, about in (("run", "run it now"), ("show", "print its script"), ("on", "keep its time"),
                       ("off", "stop keeping its time"), ("remove", "delete it")):
        sub.add_parser(cmd, help=about, description=about[0].upper() + about[1:] + ".").add_argument(
            "name", metavar="NAME")
    ls = sub.add_parser("list", help="what is saved", description="List what is saved.")
    ls.add_argument("--json", action="store_true", help="print JSON")
    sub.add_parser("serve", help="keep time until Ctrl-C", description="Run routines when due, until Ctrl-C.")
    return parser


def cli(args):
    ns = _parser().parse_args(list(args))
    try:
        return _cli(ns)
    except KeyError:
        print(term.err(f"no routine called {ns.name!r}; `phone-harness routine` lists them"), file=sys.stderr)
        return 1
    except (ValueError, SyntaxError) as e:
        print(term.err(str(e)), file=sys.stderr)
        return 2


def _cli(ns):
    if ns.cmd in (None, "list"):
        items = every_routine()
        if getattr(ns, "json", False):
            print(json.dumps([{**r, "next": next_time(r)} for r in items], indent=2))
            return 0
        if not items:
            print("no routines yet: phone-harness routine save NAME --at 09:00 < script.py")
        for r in items:
            upcoming = next_time(r)
            print(f"{'on ' if r.get('enabled') else 'off'} {r['name']:<28} {when(r):<24} "
                  f"{r.get('phone') or 'usual phone':<16} "
                  + (f"next {journal._when(upcoming)}" if upcoming else ""))
        return 0
    if ns.cmd == "save":
        if sys.stdin.isatty():
            print("paste the script, then Ctrl-D", file=sys.stderr)
        saved = save(ns.name, sys.stdin.read(), at=parse_times(ns.at), days=parse_days(ns.days),
                     every=parse_every(ns.every) if ns.every else None, phone=ns.phone,
                     timeout_minutes=ns.timeout)
        print(f"saved {saved['name']!r}, {when(saved)}")
        if saved["at"] or saved["every"]:
            print(term.note("its time counts while `phone-harness panel` or `phone-harness routine serve` is open"))
        return 0
    if ns.cmd == "run":
        return 1 if run(ns.name) else 0
    if ns.cmd == "show":
        routine = load(ns.name)
        if routine is None:
            raise KeyError(ns.name)
        print(routine["script"].rstrip())
        return 0
    if ns.cmd in ("on", "off"):
        print(f"{update(ns.name, enabled=ns.cmd == 'on')['name']}: {ns.cmd}")
        return 0
    if ns.cmd == "remove":
        remove(ns.name)
        print(f"removed {ns.name}")
        return 0
    scheduler = Scheduler()
    scheduler.start()
    time.sleep(0.2)
    print("keeping time for your routines; Ctrl-C to stop" if scheduler.keeping_time else
          "another window is already keeping time; this one takes over when it closes", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        scheduler.stop()
        return 0
