"""#386: agent browser = true -> --chrome + a fixed READ-ONLY Comet tool list; a gate key; off by default."""
import io, json, os, shlex, subprocess, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import relay  # noqa: E402
from test_config import write_cfg  # noqa: E402

AGENT = '[[agent]]\nname = "carl"\njid = "15550100002@s.whatsapp.net"\ntools = ["Read", "WebSearch"]\n'


def flag_val(args, flag):
    return args[args.index(flag) + 1].split(",") if flag in args else []


class BrowserKey(unittest.TestCase):
    def args(self, extra):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = relay.load_config(write_cfg(tmp, AGENT + extra))
            return relay.agent_args(cfg, relay.agents(cfg)[0], "s", True)

    def test_off_by_default(self):
        args = self.args("")
        self.assertNotIn("--chrome", args)
        self.assertFalse([t for t in flag_val(args, "--allowedTools") if "claude-in-chrome" in t])

    def test_on_gives_only_read_tools_and_denies_write_tools(self):
        args = self.args("browser = true\n")
        self.assertIn("--chrome", args)
        self.assertIn("--restricted", args)  # still a restricted agent
        allowed = flag_val(args, "--allowedTools")
        self.assertEqual(sorted(t for t in allowed if "claude-in-chrome" in t), sorted(relay.BROWSER_TOOLS))
        self.assertIn("WebSearch", allowed)
        denied = flag_val(args, "--disallowedTools")
        for t in ("form_input", "file_upload", "upload_image", "javascript_tool"):
            self.assertIn("mcp__claude-in-chrome__" + t, denied)
            self.assertNotIn("mcp__claude-in-chrome__" + t, allowed)

    def test_gate_key_bool_only(self):
        self.assertIn("browser", relay.CONTACT_BOOL)
        self.assertIn("browser", relay.CONTACT_KEYS)
        f, _, err = relay.parse_keys(["browser=true"])
        self.assertEqual((f, err), ({"browser": True}, []))
        _, _, err = relay.parse_keys(["browser=yes"])
        self.assertTrue(err)
        self.assertNotIn("tools", relay.CONTACT_KEYS)  # tools itself stays a hand edit

    def test_non_bool_in_config_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = relay.load_config(write_cfg(tmp, AGENT + 'browser = "yes"\n'))
            self.assertTrue(any("browser must be true or false" in e for e in relay.validate(cfg)[0]))
            ok = relay.load_config(write_cfg(tmp, AGENT + 'browser = true\n'))
            self.assertFalse(any("browser" in e for e in relay.validate(ok)[0]))


    def test_unrestricted_branch_and_tools_read_only(self):
        args = self.args('browser = true\nbrowser_sites = "yad2.co.il"\nunrestricted = true\n')
        self.assertEqual(sorted(t for t in flag_val(args, "--allowedTools") if "claude-in-chrome" in t),
                         sorted(relay.BROWSER_TOOLS))
        self.assertIn("mcp__claude-in-chrome__form_input", flag_val(args, "--disallowedTools"))
        args = self.args('tools = ["Read"]\nbrowser = true\n'.replace('tools = ["Read"]\n', ''))
        self.assertTrue([t for t in flag_val(args, "--allowedTools") if "claude-in-chrome" in t])

    def test_hook_guard_in_settings_with_sites(self):
        args = self.args('browser = true\nbrowser_sites = "yad2.co.il,carwiz.co.il"\n')
        hooks = json.loads(args[args.index("--settings") + 1])["hooks"]["PreToolUse"][0]
        self.assertEqual(hooks["matcher"], "mcp__claude-in-chrome__.*")
        cmd = hooks["hooks"][0]["command"]
        self.assertIn("browser_guard.py", cmd)
        self.assertIn("yad2.co.il", cmd)
        self.assertEqual(json.loads(args[args.index("--settings") + 1])["hooks"]["PostToolUse"][0]["matcher"],
                         "mcp__claude-in-chrome__.*")
        self.assertNotIn("hooks", json.loads(self.args("")[self.args("").index("--settings") + 1]))

    def test_tab_topic_hook_only_when_the_helper_exists(self):
        def hooks(extra):
            args = relay.agent_args(cfg, dict(relay.agents(cfg)[0], **extra), "s", True)
            return json.loads(args[args.index("--settings") + 1]).get("hooks", {})
        with tempfile.TemporaryDirectory(suffix=" x") as tmp:  # a space in the path: must stay one word
            cfg = relay.load_config(write_cfg(tmp, AGENT + "browser = true\n"))
            helper = os.path.join(cfg["paths"]["state_dir"], "tab_topic.py")
            self.assertEqual(len(hooks({})["PostToolUse"]), 1)
            os.makedirs(os.path.dirname(helper), exist_ok=True)
            with open(helper, "w"):
                pass
            h = hooks({})
            self.assertEqual(hooks({"browser": False}), {})
        self.assertEqual(len(h["PreToolUse"]), 1)  # never before a call: it cannot allow or block anything
        self.assertIn("browser_guard.py", h["PostToolUse"][0]["hooks"][0]["command"])
        e = h["PostToolUse"][1]
        self.assertEqual((e["matcher"], e["hooks"][0]["timeout"]), ("mcp__claude-in-chrome__(tabs_context_mcp|navigate)", 5))
        self.assertEqual(shlex.split(e["hooks"][0]["command"]), [sys.executable, "-I", helper, "--agent", "carl"])

    def test_validate_unrestricted_and_bad_sites(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = relay.load_config(write_cfg(tmp, AGENT + 'browser = true\nunrestricted = true\n'))
            self.assertTrue(any("restricted agent" in e for e in relay.validate(cfg)[0]))
            cfg = relay.load_config(write_cfg(tmp, AGENT + 'browser_sites = "yad2.co.il; rm"\n'))
            self.assertTrue(any("browser_sites" in e for e in relay.validate(cfg)[0]))
        self.assertTrue(relay.check_values({"browser_sites": "http://x"}))
        self.assertFalse(relay.check_values({"browser_sites": "yad2.co.il,carwiz.co.il"}))

    def test_mail_alert_run_never_gets_the_browser(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = relay.load_config(write_cfg(tmp, AGENT + 'browser = true\nbrowser_sites = "yad2.co.il"\n'))
            a = relay.agents(cfg)[0]
            seen = {}
            fake = mock.Mock(returncode=0, stdout="ok", stderr="")
            with mock.patch.object(relay, "CFG", cfg), \
                 mock.patch.object(relay, "run_claude", side_effect=lambda args, *x, **k: seen.setdefault("a", args) and fake):
                relay.mail_alert_run(a, "MAIL ALERT x")
            self.assertNotIn("--chrome", seen["a"])
            self.assertNotIn("claude-in-chrome", " ".join(seen["a"]))
            self.assertIn("--chrome", relay.agent_args(cfg, a, "s", True))


GUARD = os.path.join(os.path.dirname(__file__), "..", "scripts", "browser_guard.py")


def guard(event, *sites):
    raw = event if isinstance(event, str) else json.dumps(event)
    return subprocess.run([sys.executable, "-I", GUARD, *sites], input=raw, capture_output=True, text=True).returncode


class BrowserGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.st = os.path.join(self.tmp.name, "tabs.json")

    def tearDown(self):
        self.tmp.cleanup()

    def g(self, tool, inp, sites=("yad2.co.il",)):
        return guard({"hook_event_name": "PreToolUse", "tool_name": "mcp__claude-in-chrome__" + tool,
                      "tool_input": inp}, "--state", self.st, *sites)

    def create(self, tab):
        return guard({"hook_event_name": "PostToolUse", "tool_name": "mcp__claude-in-chrome__tabs_create_mcp",
                      "tool_input": {}, "tool_response": [{"type": "text", "text": f"Created new tab. Tab ID: {tab}"}]},
                     "--state", self.st, "yad2.co.il")

    def test_sites_strict(self):
        self.create(7)
        nav = lambda u: self.g("navigate", {"tabId": 7, "url": u})
        self.assertEqual(nav("https://www.yad2.co.il/vehicles/item/x?a=1#b"), 0)
        self.assertEqual(nav("https://yad2.co.il"), 0)
        for bad in ("https://mail.google.com/", "https://evilyad2.co.il/", "https://yad2.co.il.evil.com/",
                    "https://mail.google.com\\@yad2.co.il/", "https://mail.google.com@yad2.co.il/",
                    "https://yad2.co.il@mail.google.com/", "https://yad2.co.il/ x", "javascript:alert(1)",
                    "file:///etc/passwd", "back", "forward", ""):
            self.assertEqual(nav(bad), 2, bad)
        self.assertEqual(self.g("navigate", {"tabId": 7, "url": "https://yad2.co.il"}, sites=()), 2)

    def test_only_own_tabs(self):
        self.assertEqual(self.g("get_page_text", {"tabId": 9}), 2)  # another session's tab
        self.assertEqual(self.g("navigate", {"tabId": 9, "url": "https://www.yad2.co.il/"}), 2)
        self.assertEqual(self.g("tabs_close_mcp", {"tabId": 9}), 2)
        self.assertEqual(self.g("tabs_create_mcp", {}), 0)
        self.assertEqual(self.create(9), 0)
        self.assertEqual(self.g("navigate", {"tabId": 9, "url": "https://www.yad2.co.il/"}), 0)
        self.assertEqual(self.g("get_page_text", {"tabId": 9}), 0)
        self.assertEqual(self.g("read_page", {"tabId": "9"}), 0)
        self.assertEqual(self.g("tabs_close_mcp", {"tabId": 9}), 0)
        self.assertEqual(self.g("tabs_context_mcp", {"createIfEmpty": True}), 0)

    def test_computer_only_looks(self):
        self.create(5)
        for act in ("screenshot", "scroll", "zoom", "wait", "scroll_to"):
            self.assertEqual(self.g("computer", {"tabId": 5, "action": act}), 0, act)
        for act in ("left_click", "type", "key", "left_click_drag", "double_click", "hover", ""):
            self.assertEqual(self.g("computer", {"tabId": 5, "action": act}), 2, act)

    def test_fails_closed(self):
        self.assertEqual(guard("not json", "--state", self.st, "yad2.co.il"), 2)
        self.assertEqual(self.g("tabs_create_mcp", {"url": "https://mail.google.com"}), 2)


class BrowserShot(unittest.TestCase):
    def test_only_fresh_extension_screenshots(self):
        import time as _t
        d = tempfile.mkdtemp(prefix="claude-chrome-screenshots-", dir=tempfile.gettempdir())
        try:
            good = os.path.join(d, "screenshot-123-0.jpg")
            open(good, "wb").write(b"x" * 200)
            self.assertTrue(relay.browser_shot_ok(good))
            other = os.path.join(d, "secret.jpg")
            open(other, "wb").write(b"x")
            self.assertFalse(relay.browser_shot_ok(other))
            os.utime(good, (_t.time() - 4000, _t.time() - 4000))
            self.assertFalse(relay.browser_shot_ok(good))
            self.assertFalse(relay.browser_shot_ok("/etc/screenshot-1-0.jpg"))
        finally:
            for f in os.listdir(d):
                os.remove(os.path.join(d, f))
            os.rmdir(d)


class ImageLink(unittest.TestCase):
    def test_refuses_http_and_private_hosts(self):
        with tempfile.TemporaryDirectory() as tmp:
            for url in ("http://img.yad2.co.il/a.jpg", "https://127.0.0.1/a.jpg", "https://localhost/a.jpg",
                        "https://192.168.1.1/a.jpg", "ftp://x/a.jpg"):
                with self.assertRaises(Exception, msg=url):
                    relay.fetch_image_url(url, tmp)
            self.assertEqual(os.listdir(tmp), [])


if __name__ == "__main__":
    unittest.main()
