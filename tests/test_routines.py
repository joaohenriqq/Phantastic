"""Routines, their times, and the history they and every script leave."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from phone_harness import alerts, config, journal, routines  # noqa: E402

FAKE_ADB = ROOT / "tests" / "support" / "fake_adb.py"


def at(day, clock):
    """A January 2027 moment; the 1st is a Friday."""
    hour, minute = map(int, clock.split(":"))
    return datetime(2027, 1, day, hour, minute).timestamp()


class Home(unittest.TestCase):
    """An empty config and state, and two pretend Android phones."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "adb").mkdir()
        (self.home / "adb" / "phones.json").write_text('{"A1": "Pixel 7", "B2": "Galaxy S23"}')
        gone = {k: None for k in ("PHONE_HARNESS_PHONE", "ANDROID_SERIAL", "PHONE_HARNESS_ROUTINE",
                                  "PHONE_HARNESS_SESSION", "PHONE_HARNESS_GUARD_MODE", "PH_CLIENT")}
        patch = mock.patch.dict(os.environ, {
            "PHONE_HARNESS_HOME": str(self.home / "ph"), "FAKE_ADB_DIR": str(self.home / "adb"),
            "PHONE_HARNESS_ADB": str(FAKE_ADB), "PHONE_HARNESS_PLATFORM": "android", "PHONE_HARNESS_TELEMETRY": "0",
            "PHONE_HARNESS_ALERTS_DESKTOP": "0", "PHONE_HARNESS_LANGUAGE": "en",
            "PH_AGENT_WORKSPACE": str(self.home / "ws"),
            "PYTHONPATH": str(ROOT / "src")})
        patch.start()
        self.addCleanup(patch.stop)
        for name in gone:
            os.environ.pop(name, None)

    def script(self, code, *args, **env):
        return subprocess.run([sys.executable, "-m", "phone_harness.run", *args], input=code, text=True,
                              encoding="utf-8", capture_output=True, timeout=60, env={**os.environ, **env})

    def calls(self, phone):
        log = self.home / "adb" / phone / "calls.log"
        return log.read_text(encoding="utf-8") if log.exists() else ""

    def cli(self, module, *args, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(sys, "stdin", io.StringIO(stdin)):
            code = module.cli(list(args))
        return code, out.getvalue(), err.getvalue()


class Times(Home):
    def test_words_people_use(self):
        self.assertEqual(routines.parse_times("9h, 18:30 7"), ["07:00", "09:00", "18:30"])
        self.assertEqual(routines.parse_days("seg,quarta sexta"), ["mon", "wed", "fri"])
        self.assertEqual(routines.parse_days("sábado"), ["sat"])
        self.assertEqual(routines.parse_days("weekdays"), ["mon", "tue", "wed", "thu", "fri"])
        self.assertEqual(routines.parse_days(""), [])
        self.assertEqual([routines.parse_every(t) for t in ("30m", "2h", "45")], [30, 120, 45])
        for parse, text in ((routines.parse_times, "25:00"), (routines.parse_times, "noon"),
                            (routines.parse_days, "xyz"), (routines.parse_every, "0"), (routines.parse_every, "soon")):
            with self.subTest(text), self.assertRaises(ValueError):
                parse(text)

    def test_due_once_and_not_when_long_past(self):
        r = {"enabled": True, "at": ["09:00"], "days": []}
        last = at(4, "08:00")
        self.assertIsNone(routines.due(r, at(4, "08:59"), last))
        self.assertEqual(routines.due(r, at(4, "09:01"), last), at(4, "09:00"))
        self.assertIsNone(routines.due(r, at(4, "09:01"), at(4, "09:00")), "it already ran")
        self.assertIsNone(routines.due(r, at(4, "15:00"), last), "a 9:00 message must not go out at 15:00")
        self.assertIsNone(routines.due({**r, "enabled": False}, at(4, "09:01"), last))

    def test_days_and_repeats(self):
        monday = {"enabled": True, "at": ["09:00"], "days": ["mon"], "name": "x"}
        self.assertIsNone(routines.due(monday, at(5, "09:01"), at(5, "08:00")))
        self.assertEqual(routines.next_time(monday, at(4, "09:01")), at(11, "09:00"))
        every = {"enabled": True, "every": 30}
        self.assertIsNone(routines.due(every, 1000, 1000 - 29 * 60))
        self.assertEqual(routines.due(every, 10_000, 10_000 - 30 * 60), 10_000)

    def test_a_minute_past_midnight_still_counts_for_the_day_before(self):
        r = {"enabled": True, "at": ["23:58"], "days": ["mon"]}
        self.assertEqual(routines.due(r, at(5, "00:03"), at(4, "20:00")), at(4, "23:58"))


class Saving(Home):
    def test_save_list_show_change_and_remove(self):
        code, out, _ = self.cli(routines, "save", "Relatório das 9h", "--at", "9h", "--days", "seg", stdin="print(1)\n")
        self.assertEqual(code, 0, out)
        self.assertTrue((config.config_dir() / "routines" / "relatorio-das-9h.json").exists())
        self.assertIn("Relatório das 9h", self.cli(routines)[1])
        self.assertEqual(self.cli(routines, "show", "relatorio das 9H")[1], "print(1)\n")
        self.cli(routines, "off", "Relatório das 9h")
        self.assertIsNone(json.loads(self.cli(routines, "list", "--json")[1])[0]["next"])
        self.assertEqual(self.cli(routines, "remove", "Relatório das 9h")[0], 0)
        self.assertEqual(self.cli(routines, "run", "Relatório das 9h")[0], 1)

    def test_what_cannot_work_is_refused_now(self):
        for args, stdin in ((["save", "a"], "print("), (["save", "a"], " "), (["save", "!!!"], "print(1)"),
                            (["save", "a", "--at", "99"], "print(1)"),
                            (["save", "a", "--at", "9h", "--every", "2h"], "print(1)")):
            with self.subTest(args):
                self.assertEqual(self.cli(routines, *args, stdin=stdin)[0], 2)
        self.assertEqual(routines.every_routine(), [])

    def test_a_name_never_leaves_the_folder(self):
        self.assertEqual(routines.slug("../../etc/passwd"), "etc-passwd")


class Running(Home):
    def test_a_routine_drives_the_phone_it_names_and_leaves_a_record(self):
        routines.save("Ler", "tap_text('configuracoes', expect='Bateria')\ntype_text('segredo')\nprint('pronto')\n",
                      phone="galaxy s23")
        self.assertEqual(routines.run("ler", quiet=True), 0)
        self.assertIn("input tap", self.calls("B2"))
        self.assertNotIn("input", self.calls("A1"))
        [run] = journal.runs()
        self.assertEqual((run["routine"], run["status"], run["output"]), ("Ler", "done", "pronto\n"))
        self.assertEqual([s["helper"] for s in run["steps"] if s["helper"] in ("tap_text", "type_text")],
                         ["tap_text", "type_text"])
        self.assertNotIn("segredo", json.dumps(run))
        self.assertEqual(run["point"]["x"], 270)

    def test_a_failure_is_told_and_a_stop_is_not(self):
        routines.save("Falha", "raise RuntimeError('sem sinal')\n")
        self.assertEqual(routines.run("Falha", quiet=True), 1)
        self.assertIn("sem sinal", alerts.recent()[0]["text"])
        self.assertEqual(journal.runs()[0]["status"], "error")
        alerts.resolve()
        routines.save("Longa", "import time\ntime.sleep(30)\n")
        done = threading.Thread(target=routines.run, args=("Longa", True))
        done.start()
        live = self.until(lambda: next((r for r in journal.runs() if r["status"] == "running"), None))
        self.assertTrue(journal.stop(live["id"]))
        done.join(10)
        self.assertEqual(journal.find(live["id"])["status"], "stopped")
        self.assertFalse(journal.stop(live["id"]), "its pid may be someone else's now")
        self.assertFalse([a for a in alerts.recent() if a["open"]])

    def until(self, ready):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            value = ready()
            if value:
                return value
            time.sleep(0.05)
        self.fail("it never happened")

    def test_a_captcha_pauses_a_routine_until_it_is_gone(self):
        (self.home / "adb" / "A1").mkdir()
        screen = self.home / "adb" / "A1" / "screen.json"
        screen.write_text('"captcha"')
        routines.save("Feed", "print([o['text'] for o in screen()])\n", phone="Pixel 7")
        with mock.patch("sys.stderr"):
            running = threading.Thread(target=routines.run, args=("Feed", True))
            running.start()
            alert = self.until(lambda: next(iter(alerts.recent()), None))
            self.assertEqual((alert["kind"], alert["routine"]), ("captcha", "Feed"))
            screen.write_text('"Mensagens"')
            running.join(20)
        self.assertIn("Nova conversa", journal.runs()[0]["output"])
        self.assertFalse(alerts.recent()[0]["open"])

    def test_a_routine_waits_for_a_phone_in_use_and_a_script_only_says_so(self):
        os.environ["PHONE_HARNESS_ROUTINES_WAIT_MINUTES"] = "0"
        self.script("print(screen()[0]['text'])\n", "--phone", "pixel-7")        # remembers the name
        lock = journal.phone_lock("android:pixel-7")
        self.assertTrue(lock.acquire())
        self.addCleanup(lock.release)
        shared = self.script("print('went on')\n", "--phone", "Pixel 7")
        self.assertIn("went on", shared.stdout)
        self.assertIn("another script is using this phone", shared.stderr)
        waited = self.script("print('went on')\n", "--phone", "Pixel 7", PHONE_HARNESS_ROUTINE="x")
        self.assertNotIn("went on", waited.stdout)
        self.assertEqual(waited.returncode, 1)
        other = self.script("print('went on')\n", "--phone", "B2", PHONE_HARNESS_ROUTINE="x")
        self.assertIn("went on", other.stdout, other.stderr)


class Scheduling(Home):
    def test_it_starts_what_is_due_once(self):
        with mock.patch.object(routines.time, "time", return_value=at(4, "08:00")):
            routines.save("Nove", "print(1)\n", at=["09:00"])
        scheduler, started = routines.Scheduler(), []
        with mock.patch.object(scheduler, "start_now", lambda name: started.append(name) or True):
            for clock in ("08:59", "09:00", "09:01", "09:05"):
                scheduler.check(at(4, clock))
        self.assertEqual(started, ["Nove"])

    def test_one_keeper_of_time_per_computer(self):
        first, second = routines.Scheduler(tick=0.05), routines.Scheduler(tick=0.05)
        first.start()
        self.addCleanup(first.stop)
        self.wait_for(lambda: first.keeping_time)
        second.start()
        self.addCleanup(second.stop)
        time.sleep(0.2)
        self.assertFalse(second.keeping_time)
        first.stop()
        self.wait_for(lambda: second.keeping_time)

    def wait_for(self, ready):
        deadline = time.monotonic() + 5
        while not ready() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(ready())

    def test_a_file_edited_into_nonsense_does_not_stop_the_others(self):
        with mock.patch.object(routines.time, "time", return_value=at(4, "08:00")):
            routines.save("A quebrada", "print(1)\n", at=["09:00"])
            routines.save("Boa", "print(1)\n", at=["09:00"])
        path = config.config_dir() / "routines" / "a-quebrada.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "at": ["soon"]}))
        scheduler, started = routines.Scheduler(), []
        with mock.patch.object(scheduler, "start_now", lambda name: started.append(name) or True):
            scheduler.check(at(4, "09:00"))
        self.assertEqual(started, ["Boa"])


class History(Home):
    def test_it_keeps_the_newest_and_can_be_turned_off(self):
        with mock.patch.dict(os.environ, {"PHONE_HARNESS_HISTORY_KEEP": "2"}):
            for i in range(4):
                journal.Run(f"print({i})").begin().end("done", output=str(i))
        self.assertEqual({r["output"] for r in journal.runs()} & {"0", "1"}, set())
        self.cli(journal, "clear")
        self.assertEqual(journal.runs(), [])
        self.script("print(1)\n", PHONE_HARNESS_HISTORY_ENABLED="false")
        self.assertEqual(journal.runs(), [])

    def test_private_text_is_kept_by_length(self):
        for call in (("type_text", ("hunter2",), {}), ("send", ("input.text",), {"s": "hunter2"}),
                     ("send_imessage", ("+55119", "hunter2"), {}), ("open_url", (), {"url": "https://x/hunter2"})):
            with self.subTest(call[0]):
                self.assertNotIn("hunter2", journal.step_args(*call))
        self.assertEqual(journal.step_args("tap_text", ("Enviar",), {"timeout": 5}), "'Enviar', timeout=5")

    def test_an_id_is_never_a_path(self):
        self.assertIsNone(journal.find("../../secrets"))
        self.assertFalse(journal.stop("../../secrets"))


if __name__ == "__main__":
    unittest.main()
