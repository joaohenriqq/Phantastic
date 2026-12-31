"""tap_text and its relatives: accents, several names, waiting, and proof."""
import unittest
from unittest import mock

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from phone_harness import helpers  # noqa: E402


def box(text, x=10, y=20):
    return {"text": text, "x": x, "y": y, "w": 5, "h": 5, "confidence": 1.0}


class Screens:
    """A phone whose screen is the next of a list; the last one stays."""

    def __init__(self, *screens):
        self.screens, self.taps, self.reads = list(screens), [], 0

    def send(self, op, **kw):
        if op == "screen.text":
            self.reads += 1
            return [box(t) for t in (self.screens.pop(0) if len(self.screens) > 1 else self.screens[0])]
        if op == "input.tap":
            self.taps.append((kw["x"], kw["y"]))
            return None
        raise AssertionError(op)

    def supports(self, op):
        return False


class Matching(unittest.TestCase):
    def phone(self, *screens):
        phone = Screens(*screens)
        for target in (mock.patch.object(helpers, "phone", phone), mock.patch.object(helpers.time, "sleep"),
                       mock.patch.object(helpers, "send", phone.send)):
            target.start()
            self.addCleanup(target.stop)
        return phone

    def test_accents_may_be_left_out_and_matter_when_they_decide(self):
        self.phone(["Configurações", "Avô", "Avó"])
        self.assertEqual([o["text"] for o in helpers.find_text("configuracoes")], ["Configurações"])
        self.assertEqual([o["text"] for o in helpers.find_text("avó")], ["Avó"])
        self.assertEqual(len(helpers.find_text("avo")), 2)

    def test_any_of_several_names(self):
        self.phone(["Cancelar", "Enviar"])
        self.assertEqual(helpers.tap_text(["Send", "Enviar"])["text"], "Enviar")

    def test_it_waits_for_what_is_still_loading(self):
        phone = self.phone(["Carregando"], ["Carregando"], ["Enviar"])
        helpers.tap_text("Enviar", timeout=5)
        self.assertEqual((phone.reads, len(phone.taps)), (3, 1))

    def test_a_tap_that_did_nothing_is_an_error_and_is_not_repeated(self):
        phone = self.phone(["Enviar"])
        with self.assertRaisesRegex(RuntimeError, "'Enviada' did not appear"):
            helpers.tap_text("Enviar", expect="Enviada", expect_timeout=0)
        self.assertEqual(len(phone.taps), 1)

    def test_a_miss_names_the_closest(self):
        phone = self.phone(["Configurações", "Bateria"])
        with self.assertRaisesRegex(RuntimeError, r"closest: \['Configurações'\]"):
            helpers.tap_text("Configuracao")
        self.assertEqual((phone.reads, phone.taps), (1, []))


if __name__ == "__main__":
    unittest.main()
