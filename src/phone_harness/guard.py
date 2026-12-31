"""The watchdog: notices the screens only the phone's owner should answer.

A captcha, a sign-in code, a password, a biometric prompt, or an app saying the
account is limited. The harness never answers these. It says what it saw, tells
the owner, and waits for them, so an unattended routine pauses where it used to
tap on through whatever came next.

screen() and ui() pass what they just read through watch(), so this costs no
extra trip to the phone. What happens then is `guard.mode`:

  warn    one line on stderr, once per kind (the default for a script, whose
          agent is there to read it)
  pause   alert the owner and wait until the screen is clear, at most
          `guard.wait_minutes`, then go on; else raise HumanNeeded (the default
          for a routine, which nobody is watching)
  off     nothing

The rules are whole phrases, not single words: a chat that mentions a code or
a list with "Password" in it is not a blocked screen.
"""
import re
import sys
import time
import unicodedata

from . import config

MAX_PHRASE = 160        # longer text is an article or a message, not a prompt


class HumanNeeded(RuntimeError):
    """The phone is waiting for its owner. Retrying will not help."""


def fold(text):
    """Text as it compares: no accents, no case, single spaces."""
    text = unicodedata.normalize("NFKD", text.replace("\u2019", "'"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(text.casefold().split())


_CODE_KIND = r"(verification|security|confirmation|login|sign-in|authentication|one-time)"
_CODIGO = (r"codigo (de )?(verificacao|seguranca|confirmacao|autenticacao|verificacion|seguridad|"
           r"confirmacion|autenticacion|\d|seis|que (enviamos|voce recebeu|te enviamos|recibiste)|"
           r"enviado|recebido|recibido)")

# (kind, pattern) over folded text. The first that matches names the screen.
RULES = [(kind, re.compile(pattern)) for kind, pattern in (
    ("captcha", r"\b(re|h)?captcha\b"),
    ("captcha", r"\bi'?m not a robot\b|\bnao sou um robo\b|\bno soy un robot\b"),
    ("captcha", r"\b(verify|confirm|prove)( that)? you('re| are) (a )?human\b"),
    ("captcha", r"\b(confirme|verifique|verifica|confirma) que (voce )?(nao e um robo|e humano|eres humano|no eres un robot)"),
    ("captcha", r"\bselect all (images|squares)\b|\bselecione todas as imagens\b|\bselecciona todas las imagenes\b"),
    ("captcha", r"\b(drag|slide)\b.*\bpuzzle\b|\barraste\b.*\bquebra-cabeca\b|\b(arrastra|desliza)\b.*\brompecabezas\b"),
    ("code", r"\benter (the |your )?(\d[- ]digit |" + _CODE_KIND + r" )+(code|pin)\b"),
    ("code", r"\benter the code (we|that|sent)\b"),
    ("code", r"\b(digite|insira|informe|introduza|ingresa|introduce|escribe) (o |el |seu |tu )?" + _CODIGO),
    ("password", r"\b(enter|type) your (password|passcode|pin)\b|^enter (passcode|pin)$"),
    ("password", r"\b(digite|insira|informe|ingresa|introduce) (a |o |la |el )?(sua |seu |tu )?(senha|pin|contrasena)\b"),
    ("password", r"\b(session|sessao|sesion)( has| foi| ha)? (expired|expirou|expirada|expirado|encerrada|caducado)\b"),
    ("password", r"\byou('ve| have) been (logged|signed) out\b|\bvoce foi desconectad|\bfaca login novamente\b"),
    ("biometric", r"\b(confirm|confirme|confirmar|confirma|unlock|desbloquear) (with|com|con) (face ?id|touch ?id|biometria|(a |la |sua |a sua |tu )?(digital|huella|impressao digital))"),
    ("biometric", r"\bdouble[- ]click to (pay|confirm|install)\b|\bclique duas vezes para (pagar|confirmar|instalar)\b"),
    ("limit", r"\b(action|acao|accion) (blocked|bloqueada)\b|\bwe limit how often\b|\blimitamos a frequencia\b"),
    ("limit", r"\b(suspicious|unusual) (login |sign-in )?(activity|attempt)\b|\b(atividade|tentativa de login|actividad) (suspeita|incomum|sospechosa|inusual)\b"),
    ("limit", r"\b(account|conta|cuenta)( has been| was| is| foi| esta| ha sido| fue)?( temporarily| temporariamente| temporalmente)? "
              r"(suspended|locked|disabled|restricted|suspensa|bloqueada|desativada|restrita|suspendida|restringida)\b"),
)]

_WHAT = {
    "captcha": "a captcha",
    "code": "a request for a sign-in code",
    "password": "a request to sign in",
    "biometric": "a Face ID, fingerprint or payment prompt",
    "limit": "a notice that the account is limited",
}


def detect(boxes):
    """The first screen in `boxes` that needs the owner: {kind, what, text}, or
    None. `boxes` are screen() boxes or ui() nodes."""
    for box in boxes:
        text = box.get("text") or box.get("desc") or ""
        if not text or len(text) > MAX_PHRASE:
            continue
        folded = fold(text)
        for kind, pattern in RULES:
            if pattern.search(folded):
                return {"kind": kind, "what": _WHAT[kind], "text": text.strip()}
    return None


_noted = set()          # kinds this process has already mentioned
silent = False          # for a caller that reports what detect() finds itself (mcp_server.py)


def watch(boxes, read):
    """Pass on what was just read, or what is there once the owner has dealt
    with it. `read()` reads the same thing again without coming back here."""
    mode = str(config.get("guard.mode")).lower()
    if silent or mode not in ("warn", "pause"):
        return boxes
    found = detect(boxes)
    if not found:
        return boxes
    if mode == "pause":
        return wait_until_clear(found, read)
    if found["kind"] not in _noted:
        _noted.add(found["kind"])
        print(f"phone-harness: this looks like {found['what']} ({found['text']!r}). Only the phone's "
              "owner should answer it: tell them, then wait_for_human().", file=sys.stderr)
    return boxes


def wait_until_clear(found, read, timeout=None, interval=3.0):
    """Alert the owner, then read until the screen no longer needs them.
    Returns what is on screen then; HumanNeeded when time runs out."""
    from . import alerts
    if timeout is None:
        timeout = 60 * float(config.get("guard.wait_minutes"))
    alert = alerts.send(found["kind"], detail=found["text"])
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(min(interval, max(0.0, deadline - time.monotonic())))
        try:
            boxes = read()
        except RuntimeError:            # locked or mid-transition: still theirs
            continue
        if not detect(boxes):
            alerts.resolve(alert)
            return boxes
    raise HumanNeeded(f"the phone shows {found['what']} ({found['text']!r}) and nobody answered it "
                      f"within {timeout / 60:g} minutes. The owner has to do that part.")
