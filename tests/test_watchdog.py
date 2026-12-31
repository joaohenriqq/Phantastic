"""The watchdog: what it calls a screen for the owner, what it lets pass, and
what a script and a routine each do about one."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from phone_harness import alerts, guard  # noqa: E402
from phone_harness.guard import HumanNeeded, detect  # noqa: E402


def boxes(*texts):
    return [{"text": t} for t in texts]


class Detect(unittest.TestCase):
    def test_screens_that_need_the_owner(self):
        for kind, texts in {
            "captcha": ("I'm not a robot", "I\u2019m not a robot", "Não sou um robô", "No soy un robot",
                        "Verify you are human", "Confirme que você não é um robô", "Drag the slider to fit the puzzle",
                        "Arraste a peça para completar o quebra-cabeça", "reCAPTCHA"),
            "code": ("Enter the 6-digit code", "Enter your verification code", "Digite o código de verificação",
                     "Insira o código que enviamos para você", "Introduce el código de seguridad",
                     "Digite o código de 6 dígitos"),
            "password": ("Enter your password", "Digite sua senha", "Insira a senha", "Ingresa tu contraseña",
                         "Sua sessão expirou", "You've been logged out", "Enter Passcode"),
            "biometric": ("Confirm with Face ID", "Confirme com a digital", "Double Click to Pay",
                          "Clique duas vezes para pagar"),
            "limit": ("Action Blocked", "Ação bloqueada", "Sua conta foi temporariamente suspensa",
                      "Your account has been locked", "Suspicious login attempt", "Tentativa de login suspeita"),
        }.items():
            for text in texts:
                with self.subTest(text):
                    found = detect(boxes("Loja", text, "OK"))
                    self.assertIsNotNone(found)
                    self.assertEqual((found["kind"], found["text"]), (kind, text))

    def test_everyday_screens_pass(self):
        for text in ("Password", "Senhas", "Código do produto: 4412", "Seu pedido foi confirmado",
                     "Digite uma mensagem", "Verification", "Conta", "Robô aspirador em promoção", "Senha e segurança",
                     "Meu código de barras não funciona", "Digite o código do cupom", "Enter a promo code",
                     "Account", "Human resources", "Puzzle games", "Face ID & Passcode",
                     "a " * 90 + "enter your password"):
            with self.subTest(text):
                self.assertIsNone(detect(boxes(text)))

    def test_a_node_without_text_is_read_by_its_description(self):
        self.assertEqual(detect([{"text": "", "desc": "I'm not a robot"}])["kind"], "captcha")


class Watch(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = {"PHONE_HARNESS_HOME": home.name, "PHONE_HARNESS_ALERTS_DESKTOP": "0", "PHONE_HARNESS_LANGUAGE": "pt"}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        guard._noted.clear()
        self.err = io.StringIO()

    def watch(self, mode, first, *later):
        later = iter(later)
        with mock.patch.dict(os.environ, {"PHONE_HARNESS_GUARD_MODE": mode}), \
                mock.patch.object(guard.time, "sleep"), contextlib.redirect_stderr(self.err):
            return guard.watch(first, lambda: next(later))

    def test_a_script_is_told_once_and_goes_on(self):
        captcha = boxes("I'm not a robot")
        self.assertIs(self.watch("warn", captcha), captcha)
        self.watch("warn", captcha)
        self.assertEqual(self.err.getvalue().count("a captcha"), 1)
        self.assertEqual(alerts.recent(), [])

    def test_a_routine_waits_for_the_owner_and_goes_on_with_what_is_there_then(self):
        after = boxes("Feed")
        out = self.watch("pause", boxes("Digite sua senha"), boxes("Digite sua senha"), after)
        self.assertIs(out, after)
        [alert] = alerts.recent()
        self.assertEqual((alert["kind"], alert["open"]), ("password", False))
        self.assertIn("precisa de você", alert["title"])

    def test_a_routine_gives_up_when_nobody_comes(self):
        captcha = boxes("I'm not a robot")
        with mock.patch.dict(os.environ, {"PHONE_HARNESS_GUARD_WAIT_MINUTES": "0"}), \
                self.assertRaisesRegex(HumanNeeded, "nobody answered"):
            self.watch("pause", captcha)
        self.assertTrue(alerts.recent()[0]["open"])

    def test_off_is_off(self):
        self.watch("off", boxes("I'm not a robot"))
        self.assertEqual(self.err.getvalue(), "")


class Alerts(Watch):
    def test_the_owners_command_gets_the_text_as_data(self):
        with mock.patch.dict(os.environ, {"PHONE_HARNESS_ALERTS_COMMAND": "notify"}), \
                mock.patch.object(alerts.subprocess, "Popen") as run, contextlib.redirect_stderr(self.err):
            alerts.send("human", detail='"; rm -rf ~')
        [call] = run.call_args_list
        self.assertEqual(call.args, ("notify",))
        self.assertEqual(call.kwargs["env"]["PH_ALERT_TEXT"], '"; rm -rf ~')

    def test_mac_notifications_pass_screen_text_as_arguments(self):
        with mock.patch.object(alerts.sys, "platform", "darwin"), \
                mock.patch.object(alerts.subprocess, "Popen") as run:
            alerts._desktop("Título", 'x" & (do shell script "id")')
        argv = run.call_args.args[0]
        self.assertEqual(argv[-2:], ["Título", 'x" & (do shell script "id")'])
        self.assertFalse(any("do shell" in a for a in argv[:-1]))


if __name__ == "__main__":
    unittest.main()
