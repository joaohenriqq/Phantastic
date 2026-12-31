"""Getting the owner's attention: a desktop notification, the panel's banner,
and whatever command they chose.

`alerts.command` is run by the shell for every alert, with PH_ALERT_KIND,
PH_ALERT_TITLE and PH_ALERT_TEXT in its environment: the place to hook up a
message to another device. Nothing here leaves this computer on its own, and a
failure to notify never fails the script that asked.
"""
import locale
import os
import shutil
import subprocess
import sys
import time
import uuid

from . import config

KEEP = 50

_TITLES = {
    "en": {"captcha": "The phone needs you: captcha", "code": "The phone needs you: sign-in code",
           "password": "The phone needs you: sign in", "biometric": "The phone needs you: confirm it is you",
           "limit": "An app limited this account", "human": "The phone needs you",
           "failed": "A routine stopped", "skipped": "A routine did not run"},
    "pt": {"captcha": "O celular precisa de você: captcha", "code": "O celular precisa de você: código de acesso",
           "password": "O celular precisa de você: login", "biometric": "O celular precisa de você: confirme que é você",
           "limit": "Um app limitou esta conta", "human": "O celular precisa de você",
           "failed": "Uma rotina parou", "skipped": "Uma rotina não rodou"},
    "es": {"captcha": "El teléfono te necesita: captcha", "code": "El teléfono te necesita: código de acceso",
           "password": "El teléfono te necesita: inicia sesión", "biometric": "El teléfono te necesita: confirma que eres tú",
           "limit": "Una app limitó esta cuenta", "human": "El teléfono te necesita",
           "failed": "Una rutina se detuvo", "skipped": "Una rutina no se ejecutó"},
}


def language():
    """`language` in the config, else the computer's: 'en', 'pt' or 'es'."""
    chosen = str(config.get("language") or "")
    if not chosen:
        chosen = next((os.environ[n] for n in ("LC_ALL", "LC_MESSAGES", "LANG") if os.environ.get(n)), "")
    if not chosen:
        try:
            chosen = locale.getlocale()[0] or ""
        except ValueError:
            pass
    code = chosen[:2].lower()
    return code if code in _TITLES else "en"


def _path():
    return config.state_dir() / "alerts.json"


def recent():
    """The last alerts, newest first."""
    items = config._read(_path(), {}).get("alerts")
    return [a for a in items if isinstance(a, dict)] if isinstance(items, list) else []


def _save(items):
    try:
        config._write(_path(), {"alerts": items[:KEEP]})
    except OSError:
        pass


def send(kind, detail=""):
    """Tell the owner. Returns the alert's id."""
    titles = _TITLES[language()]
    title = titles.get(kind, titles["human"])
    alert = {"id": uuid.uuid4().hex[:12], "kind": kind, "title": title, "text": str(detail)[:300],
             "at": time.time(), "open": True, "routine": os.environ.get("PHONE_HARNESS_ROUTINE") or None}
    _save([alert, *recent()])
    print(f"phone-harness: {title}" + (f" - {alert['text']}" if alert["text"] else ""), file=sys.stderr)
    body = f"{alert['routine']}: {alert['text']}" if alert["routine"] else alert["text"]
    if config.get("alerts.desktop"):
        _desktop(title, body)
    _command(kind, title, body)
    return alert["id"]


def resolve(alert_id=None):
    """Close one alert, or all of them."""
    items = recent()
    for a in items:
        if alert_id in (None, a.get("id")):
            a["open"] = False
    _save(items)


def _spawn(argv, **kw):
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, **kw)
    except OSError:
        pass


def _desktop(title, body):
    """A notification with a sound. The text is passed as data on every system,
    never as script source: it can be anything an app put on the screen."""
    if sys.platform == "darwin":
        _spawn(["osascript", "-e", "on run argv", "-e",
                'display notification (item 2 of argv) with title (item 1 of argv) sound name "Glass"',
                "-e", "end run", title, body])
    elif sys.platform == "win32":
        _spawn(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
                "$n=New-Object System.Windows.Forms.NotifyIcon;"
                "$n.Icon=[System.Drawing.SystemIcons]::Information;$n.Visible=$true;"
                "[System.Media.SystemSounds]::Exclamation.Play();"
                "$n.ShowBalloonTip(10000,$env:PH_ALERT_TITLE,($env:PH_ALERT_TEXT+' '),'Info');"
                "Start-Sleep 11;$n.Dispose()"],
               env={**os.environ, "PH_ALERT_TITLE": title, "PH_ALERT_TEXT": body},
               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    elif shutil.which("notify-send"):
        _spawn(["notify-send", "--app-name=Phone Harness", "--urgency=critical", "--", title, body])


def _command(kind, title, body):
    command = config.get("alerts.command")
    if command:
        _spawn(str(command), shell=True,
               env={**os.environ, "PH_ALERT_KIND": kind, "PH_ALERT_TITLE": title, "PH_ALERT_TEXT": body})
