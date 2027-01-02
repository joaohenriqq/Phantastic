"""The phone as MCP tools: both generations of the protocol, and the tools."""
import json
import os
import subprocess
import sys
import unittest

import test_routines
from phone_harness import journal, mcp_server, routines

META = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {}}


def ask(method, params=None, id=1):
    message = {"jsonrpc": "2.0", "id": id, "method": method}
    return json.dumps({**message, **({} if params is None else {"params": params})})


class Protocol(unittest.TestCase):
    def result(self, *args):
        reply = mcp_server.respond(ask(*args))
        self.assertNotIn("error", reply)
        return reply["result"]

    def error(self, line):
        return mcp_server.respond(line)["error"]["code"]

    def test_a_client_that_says_hello(self):
        for asked, given in (("2025-06-18", "2025-06-18"), ("2025-11-25", "2025-11-25"), ("1999-01-01", "2025-11-25")):
            hello = self.result("initialize", {"protocolVersion": asked, "capabilities": {}})
            self.assertEqual(hello["protocolVersion"], given)
            self.assertEqual(hello["serverInfo"]["name"], "phone-harness")
        self.assertIsNone(mcp_server.respond('{"jsonrpc":"2.0","method":"notifications/initialized"}'))
        self.assertEqual(self.result("ping"), {})
        self.assertEqual(set(self.result("tools/list")), {"tools"})

    def test_a_client_that_sends_its_version_every_time(self):
        found = self.result("server/discover", {"_meta": META})
        self.assertEqual((found["resultType"], found["supportedVersions"][0]), ("complete", "2026-07-28"))
        listed = self.result("tools/list", {"_meta": META})
        self.assertLessEqual({"resultType", "ttlMs", "cacheScope", "tools", "_meta"}, set(listed))
        old = {**META, "io.modelcontextprotocol/protocolVersion": "2031-01-01"}
        reply = mcp_server.respond(ask("tools/list", {"_meta": old}))
        self.assertEqual((reply["error"]["code"], reply["error"]["data"]["requested"]), (-32022, "2031-01-01"))
        self.assertEqual(self.error(ask("tools/list", {"_meta": {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28"}})), -32602)
        self.assertEqual(self.error(ask("ping", {"_meta": META})), -32601)

    def test_what_makes_no_sense_gets_an_error_and_not_a_crash(self):
        for line, code in (("{", -32700), ("[]", -32600), ("{}", -32600), (ask("nope"), -32601),
                           (ask("tools/call", {"name": "rm"}), -32602), (ask("tools/list", [1]), -32602)):
            with self.subTest(line):
                self.assertEqual(self.error(line), code)
        self.assertIsNone(mcp_server.respond('{"jsonrpc":"2.0","id":9,"result":{}}'))

    def test_every_tool_has_a_worker_and_a_closed_schema(self):
        self.assertEqual(set(mcp_server._BY_NAME), set(mcp_server._ON_PHONE) | set(mcp_server._WITHOUT))
        for tool in mcp_server.TOOLS:
            schema = tool["inputSchema"]
            self.assertFalse(schema["additionalProperties"])
            self.assertLessEqual(set(schema["required"]), set(schema["properties"]))

    def test_wrong_arguments_come_back_as_words_the_model_can_use(self):
        for name, given, why in (("phone_tap_text", {}, "text is missing"), ("phone_tap_text", {"text": 3}, "must be a string"),
                                 ("phone_scroll", {"direction": "in"}, "one of down"), ("phone_history", {"limit": True}, "integer"),
                                 ("phone_status", {"code": "x"}, "there is no code")):
            with self.subTest(name=name, given=given):
                result = mcp_server.call(name, given)
                self.assertTrue(result["isError"])
                self.assertIn(why, result["content"][0]["text"])


class Tools(test_routines.Home):
    """Through a real process, as a client starts it, on one pretend phone."""

    def setUp(self):
        super().setUp()
        (self.home / "adb" / "phones.json").write_text('{"A1": "Pixel 7"}')

    def talk(self, *calls):
        lines = "".join(ask("tools/call", {"name": name, "arguments": given}, i) + "\n"
                        for i, (name, given) in enumerate(calls))
        done = subprocess.run([sys.executable, "-m", "phone_harness.run", "mcp"], input=lines, text=True,
                              encoding="utf-8", capture_output=True, timeout=60)
        replies = [json.loads(line) for line in done.stdout.splitlines()]      # stdout is protocol only
        self.assertEqual([r["id"] for r in replies], list(range(len(calls))), done.stderr)
        return [r["result"] for r in replies]

    def test_acting_shows_the_result_in_the_same_answer(self):
        opened, picture, tapped, missed, typed, history = self.talk(
            ("phone_tap_text", {"text": "configuracoes", "expect": "Bateria"}),
            ("phone_screenshot", {}),
            ("phone_tap_at", {"x": 50, "y": 62, "image_width": 135, "image_height": 300}),
            ("phone_tap_text", {"text": "Bateri4", "timeout": 0}),
            ("phone_type", {"text": "segredo"}),
            ("phone_history", {}))
        self.assertIn("Rede e internet  @400,500", opened["content"][0]["text"])
        self.assertEqual((picture["content"][0]["type"], picture["content"][0]["mimeType"]), ("image", "image/png"))
        self.assertIn("135x300", picture["content"][1]["text"])
        self.assertIn("tapped 400,496", tapped["content"][0]["text"])
        self.assertTrue(missed["isError"])
        self.assertIn("closest: ['Bateria']", missed["content"][0]["text"])
        self.assertIn("typed 7 characters", typed["content"][0]["text"])
        self.assertIn("MCP", history["content"][0]["text"])
        [run] = journal.runs()
        self.assertEqual((run["status"], [s["helper"] for s in run["steps"]]),
                         ("done", ["tap_text", "screenshot", "tap_at", "tap_text", "type"]))
        self.assertNotIn("segredo", json.dumps(run))

    def test_a_captcha_is_the_first_thing_the_model_reads(self):
        (self.home / "adb" / "A1").mkdir()
        (self.home / "adb" / "A1" / "screen.json").write_text('"captcha"')
        [seen] = self.talk(("phone_read_screen", {}))
        self.assertTrue(seen["content"][0]["text"].startswith("STOP: this looks like a captcha"))

    def test_a_routine_runs_even_after_the_same_client_used_the_phone(self):
        os.environ["PHONE_HARNESS_ROUTINES_WAIT_MINUTES"] = "0.05"
        routines.save("Ler", "print(screen()[0]['text'])\n")
        _, ran, none = self.talk(("phone_read_screen", {}), ("phone_run_routine", {"name": "ler"}),
                                 ("phone_run_routine", {"name": "nada"}))
        self.assertEqual((ran["isError"], ran["content"][0]["text"]), (False, "finished: ler\nConfigurações"))
        self.assertTrue(none["isError"])

    def test_the_settings_it_prints_start_it(self):
        out = subprocess.run([sys.executable, "-m", "phone_harness.run", "mcp", "--print-config"],
                             capture_output=True, text=True, timeout=30).stdout
        entry = json.loads(out)["mcpServers"]["phone"]
        done = subprocess.run([entry["command"], *entry["args"]], input=ask("ping") + "\n", capture_output=True,
                              text=True, timeout=30)
        self.assertEqual(json.loads(done.stdout)["result"], {})



class VisionTools(unittest.TestCase):
    """The glue between the MCP arguments and the helpers they call."""

    class H:
        def __init__(self):
            self.calls = {}

        def walk_list(self, **kw):
            self.calls["walk_list"] = kw
            return {"items": [], "screens": 1}

        def hold_until_done(self, box, **kw):
            self.calls["hold"] = box
            return {}

        def image_point(self, x, y, image_size):
            return x / 2, y / 2                    # a Retina screenshot

    def test_the_list_is_saved_where_asked(self):
        h = self.H()
        mcp_server._extract_list(h, {"directory": "/tmp/menu"})
        self.assertEqual(h.calls["walk_list"]["output"], "/tmp/menu")

    def test_a_screenshot_box_is_held_in_device_points(self):
        h = self.H()
        mcp_server._hold(h, {"x": 40, "y": 500, "w": 200, "h": 40,
                             "image_width": 840, "image_height": 600})
        self.assertEqual(h.calls["hold"], {"x": 20, "y": 250, "w": 100, "h": 20})

if __name__ == "__main__":
    unittest.main()
