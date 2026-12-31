"""The panel's server: who may ask it, and what it does to which phone."""
import http.client
import json
import os
import re
import subprocess
import sys
import threading
import unittest
from unittest import mock

import test_routines
from test_routines import ROOT
from phone_harness import alerts, config, panel, routines


class Served(test_routines.Home):
    def setUp(self):
        super().setUp()
        self.server = panel.Panel(0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def ask(self, method, path, body=None, headers=None, key=True):
        c = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=30)
        self.addCleanup(c.close)
        headers = dict(headers or {})
        if key:
            headers.setdefault("Authorization", f"Bearer {self.server.key}")
        c.request(method, path, None if body is None else json.dumps(body), headers)
        r = c.getresponse()
        return r, r.read()

    def post(self, what, **body):
        r, answer = self.ask("POST", "/api/" + what, body)
        return r.status, json.loads(answer)


class Door(Served):
    def test_nothing_without_the_key(self):
        for method, path in (("GET", "/"), ("GET", "/api/state"), ("GET", "/api/screen?phone=x"), ("POST", "/api/tap"),
                             ("GET", "/?k=wrong"), ("GET", "/?k=%C3%A9")):
            with self.subTest(path):
                self.assertEqual(self.ask(method, path, key=False)[0].status, 401)
        for headers in ({"Authorization": "Bearer nope"}, {"Cookie": f"phone_harness_{self.server.port}=nope"}):
            self.assertEqual(self.ask("GET", "/api/state", headers=headers, key=False)[0].status, 401)

    def test_the_link_gives_the_page_its_cookie(self):
        r, _ = self.ask("GET", f"/?k={self.server.key}", key=False)
        self.assertEqual((r.status, r.headers["Location"]), (303, "/"))
        self.assertIn("HttpOnly; SameSite=Strict", r.headers["Set-Cookie"])
        cookie = {"Cookie": r.headers["Set-Cookie"].split(";")[0]}
        page, html = self.ask("GET", "/", headers=cookie, key=False)
        self.assertEqual(page.status, 200)
        nonce = page.headers["Content-Security-Policy"].split("'nonce-")[1].split("'")[0]
        self.assertEqual(html.count(nonce.encode()), 2)
        self.assertNotIn(b"{{", html)
        self.assertNotIn(self.server.key.encode(), html)

    def test_another_site_in_the_same_browser_cannot_use_the_cookie(self):
        cookie = {"Cookie": f"phone_harness_{self.server.port}={self.server.key}"}
        self.assertEqual(self.ask("POST", "/api/alerts", {}, cookie, key=False)[0].status, 401)
        page = {**cookie, "X-Phone-Harness": "1"}
        self.assertEqual(self.ask("POST", "/api/alerts", {}, page, key=False)[0].status, 200)
        for wrong in ({"Origin": "https://evil.example"}, {"Host": f"evil.example:{self.server.port}"},
                      {"Origin": f"http://127.0.0.1:{self.server.port + 1}"}, {"Origin": "null"}):
            with self.subTest(wrong):
                self.assertEqual(self.ask("POST", "/api/alerts", {}, {**page, **wrong}, key=False)[0].status, 403)
        self.assertEqual(self.ask("GET", "/api/state", headers={"Host": "evil.example"})[0].status, 403)

    def test_only_this_computer_can_reach_it(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_odd_requests_are_answered(self):
        for what, body, status in (("nope", {}, 404), ("tap", {"phone": "android:pixel-7", "x": 2, "y": 0}, 400),
                                   ("tap", {"x": 0.5}, 400), ("key", {"phone": "android:pixel-7", "key": "power"}, 400),
                                   ("tap", {"phone": "android:gone", "x": 0, "y": 0}, 409),
                                   ("routine", {"name": "none", "action": "run"}, 404),
                                   ("schedule", {"name": "none", "at": "25h"}, 400), ("language", {"language": "xx"}, 400)):
            with self.subTest(what=what, body=body):
                r, answer = self.ask("POST", "/api/" + what, body)
                self.assertEqual(r.status, status, answer)
                self.assertIn("error", json.loads(answer))
        self.assertEqual(self.ask("POST", "/api/tap", [1])[0].status, 400)
        self.assertEqual(self.ask("POST", "/api/text", {"text": "x" * 70000})[0].status, 413)


class Driving(Served):
    def test_each_phone_gets_its_own_touches(self):
        state = json.loads(self.ask("GET", "/api/state")[1])
        self.assertEqual({p["id"]: p["state"] for p in state["phones"] if p["kind"] == "android"},
                         {"android:pixel-7": "ready", "android:galaxy-s23": "ready"})
        self.assertEqual(self.post("tap", phone="android:pixel-7", x=0.25, y=0.25), (200, {"ok": True}))
        self.assertEqual(self.post("text", phone="android:galaxy-s23", text="oi")[0], 200)
        self.assertEqual(self.post("drag", phone="android:pixel-7", x1=0.5, y1=0.8, x2=0.5, y2=0.3)[0], 200)
        self.assertEqual(self.post("key", phone="android:pixel-7", key="home")[0], 200)
        self.assertIn("input tap 270 600", self.calls("A1"))
        self.assertIn("KEYCODE_HOME", self.calls("A1"))
        self.assertNotIn("input text", self.calls("A1"))
        self.assertIn("input text", self.calls("B2"))
        self.assertNotIn("input tap", self.calls("B2"))

    def test_the_screen_comes_with_its_size_and_what_the_phone_can_do(self):
        r, png = self.ask("GET", "/api/screen?phone=android%3Apixel-7")
        self.assertEqual((r.status, png[:4]), (200, b"\x89PNG"))
        self.assertEqual(json.loads(r.headers["X-Phone-Bounds"]), {"x": 0, "y": 0, "w": 1080, "h": 2400})
        self.assertEqual(r.headers["X-Phone-Can"], "nav.back,nav.recents")

    def test_routines_from_the_page(self):
        routines.save("Relatório", "print('feito')\n", at=["09:00"], phone="Pixel 7")
        self.assertEqual(self.post("schedule", name="Relatório", at="8h, 18:30", days="mon,tue")[0], 200)
        saved = routines.load("Relatório")
        self.assertEqual((saved["at"], saved["days"], saved["script"]), (["08:00", "18:30"], ["mon", "tue"], "print('feito')\n"))
        self.post("routine", name="Relatório", action="off")
        self.assertFalse(routines.load("Relatório")["enabled"])
        self.assertEqual(self.post("routine", name="Relatório", action="run"), (200, {"ok": True, "started": True}))
        self.server.scheduler._busy["relatorio"].join(20)
        [run] = json.loads(self.ask("GET", "/api/state")[1])["runs"]
        self.assertEqual((run["routine"], run["status"], run["phone"]), ("Relatório", "done", "android:pixel-7"))
        self.post("routine", name="Relatório", action="remove")
        self.assertEqual(routines.every_routine(), [])

    def test_it_cannot_be_given_a_script(self):
        routines.save("A", "print(1)\n")
        self.post("schedule", name="A", script="import os", at="9h")
        self.assertEqual(routines.load("A")["script"], "print(1)\n")

    def test_alerts_and_language(self):
        with mock.patch("sys.stderr"):
            alerts.send("human", "Aprove o pagamento")
        os.environ.pop("PHONE_HARNESS_LANGUAGE")
        self.post("language", language="pt")
        state = json.loads(self.ask("GET", "/api/state")[1])
        self.assertEqual((state["language"], [a["text"] for a in state["alerts"]]), ("pt", ["Aprove o pagamento"]))
        self.post("alerts", id=state["alerts"][0]["id"])
        self.assertEqual(json.loads(self.ask("GET", "/api/state")[1])["alerts"], [])


class Command(test_routines.Home):
    def test_a_second_panel_finds_the_first(self):
        args = [sys.executable, "-m", "phone_harness.run", "panel", "--no-browser", "--port", "0"]
        first = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            link = first.stdout.readline().split(": ", 1)[1].strip()
            again = subprocess.run(args, capture_output=True, text=True, timeout=30)
            self.assertIn(link, again.stdout)
            note = config.run_dir() / "panel.json"
            if os.name != "nt":
                self.assertEqual(note.stat().st_mode & 0o077, 0, "the key is the owner's alone")
        finally:
            first.terminate()
            first.communicate(timeout=10)


class Page(unittest.TestCase):
    def test_it_asks_nothing_of_the_internet_and_says_everything_in_three_languages(self):
        html = (ROOT / "src" / "phone_harness" / "panel.html").read_text(encoding="utf-8")
        self.assertNotIn("https://", html)
        self.assertNotIn("innerHTML", html)
        keys = [set(re.findall(r'(?:^ *|,|\{)([a-z0-9]+):["\[]', html.split(f" {code}:")[1].split("}")[0], re.M))
                for code in ("pt", "en", "es")]
        self.assertGreater(len(keys[0]), 30)
        self.assertEqual(keys[0], keys[1])
        self.assertEqual(keys[0], keys[2])


if __name__ == "__main__":
    unittest.main()
