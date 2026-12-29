"""29 Dec 2026: the watchdog runs on the same Mac and sends through the same bridge, so it is silent when they die.
An outside timer now gets a ping only while the relay beats and the bridge is connected to WhatsApp.
Real local servers, no mocks of urllib. Run: python3 -m unittest discover tests"""
import contextlib, http.server, importlib.util, io, os, socket, subprocess, sys, tempfile, threading, time, unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(__file__), "..")
spec = importlib.util.spec_from_file_location("relay_watchdog", os.path.join(ROOT, "scripts", "relay_watchdog.py"))
watchdog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watchdog)


class DeadMansSwitch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.health, self.auth, self.body = (200, b'{"connected": true}'), [], b"OK"
        case = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                code, body = case.health if self.path == "/api/health" else (200, case.body)
                case.auth.append(self.headers.get("Authorization"))
                self.send_response(code)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.base = f"http://127.0.0.1:{self.srv.server_port}"
        self.hb = os.path.join(self.tmp.name, "heartbeat")
        open(self.hb, "w").close()
        self.s = {"state": self.tmp.name, "api": self.base + "/api"}
        self.file = os.path.join(self.tmp.name, "ping-url")

    def test_alive_only_when_relay_and_bridge_are_up(self):
        self.assertTrue(watchdog.alive(self.s, "tok"))
        self.assertEqual(self.auth, ["Bearer tok"])
        for bad in ((503, b'{"connected": false}'), (200, b'{"connected": false}'), (200, b'{"connected": "true"}'),
                    (200, b"{}"), (200, b"[]"), (200, b"<html>"), (401, b"")):
            self.health = bad
            self.assertFalse(watchdog.alive(self.s, "tok"), bad)

    def test_old_or_missing_heartbeat_is_not_alive(self):
        self.assertFalse(watchdog.alive(self.s, "tok", time.time() + watchdog.STALE + 1))
        self.assertFalse(watchdog.alive(self.s, "tok", time.time() - 3600), "a heartbeat from the future")
        os.remove(self.hb)
        self.assertFalse(watchdog.alive(self.s, "tok"))

    def test_dead_bridge_is_not_alive(self):
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.s["api"] = f"http://127.0.0.1:{free.getsockname()[1]}/api"
            self.assertFalse(watchdog.alive(self.s, "tok"))

    def test_no_file_is_off(self):
        with mock.patch.object(watchdog.urllib.request, "urlopen", side_effect=AssertionError("no request")):
            self.assertEqual(watchdog.ping(self.file), "")

    def test_a_bad_file_or_answer_never_shows_the_address(self):
        real = watchdog.urllib.request.urlopen
        for content, answer in (("http://x.test/SECRET", None), ("", None), ("https://x.test/SECRET two", None),
                                ("https://127.0.0.1:1/SECRET", None), ("https://x.test/SECRET", b"OK (not found)")):
            with open(self.file, "w") as f:
                f.write(content)
            self.body = answer or b"OK"
            to = (lambda url, timeout: real(self.base + "/ping", timeout=timeout)) if answer else real
            with mock.patch.object(watchdog.urllib.request, "urlopen", to):
                bad = watchdog.ping(self.file)
            self.assertTrue(bad, content)
            self.assertNotIn("SECRET", bad)

    def test_ping_sent(self):
        with open(self.file, "w") as f:
            f.write("https://x.test/SECRET\n")
        got, real = [], watchdog.urllib.request.urlopen
        with mock.patch.object(watchdog.urllib.request, "urlopen",
                               lambda url, timeout: got.append(url) or real(self.base + "/ping", timeout=timeout)):
            self.assertEqual(watchdog.ping(self.file), "")
        self.assertEqual(got, ["https://x.test/SECRET"])

    def run_main(self, tick="ok"):
        """main() with the parts around it stubbed: which pings go out, and what the log shows."""
        s = {**self.s, "enabled": True, "owner": "1@s.whatsapp.net"}
        pings, out = [], io.StringIO()
        with mock.patch.object(watchdog, "settings", lambda c: s), mock.patch.object(watchdog, "token", lambda s: "tok"), \
                mock.patch.object(watchdog, "tick", lambda s: tick), \
                mock.patch.object(watchdog, "ping", lambda: pings.append(1) or "HTTP 500"), contextlib.redirect_stdout(out):
            self.assertEqual(watchdog.main([]), 0)
        return len(pings), out.getvalue()

    def test_main_pings_only_when_alive(self):
        n, log = self.run_main()
        self.assertEqual(n, 1)
        self.assertIn("ping not sent: HTTP 500", log)
        self.health = (503, b'{"connected": false}')
        self.assertEqual(self.run_main(), (0, ""))

    def test_the_old_watchdog_acts_before_the_ping(self):
        order = []
        s = {**self.s, "enabled": True, "owner": "1@s.whatsapp.net"}
        with mock.patch.object(watchdog, "settings", lambda c: s), mock.patch.object(watchdog, "token", lambda s: "tok"), \
                mock.patch.object(watchdog, "tick", lambda s: order.append("tick") or "ok"), \
                mock.patch.object(watchdog, "ping", lambda: order.append("ping") or ""):
            watchdog.main([])
        self.assertEqual(order, ["tick", "ping"])

    def test_http_error_shows_only_the_code(self):
        with open(self.file, "w") as f:
            f.write("https://x.test/SECRET")
        err = watchdog.urllib.error.HTTPError("https://x.test/SECRET", 500, "SECRET", {}, None)
        with mock.patch.object(watchdog.urllib.request, "urlopen", side_effect=err):
            self.assertEqual(watchdog.ping(self.file), "HTTP 500")

    def test_a_hanging_answer_ends_the_job(self):
        code = ("import importlib.util, signal, sys, time\n"
                "sp = importlib.util.spec_from_file_location('w', sys.argv[1]); w = importlib.util.module_from_spec(sp)\n"
                "sp.loader.exec_module(w); real = signal.alarm; signal.alarm = lambda n: real(min(n, 1))\n"
                "w.settings = lambda c: {'enabled': True, 'owner': 'x'}; w.token = lambda s: ''; w.tick = lambda s: 'ok'\n"
                "w.alive = lambda s, t: True; w.ping = lambda: time.sleep(20)\nw.main([])")
        p = subprocess.run([sys.executable, "-c", code, os.path.join(ROOT, "scripts", "relay_watchdog.py")], timeout=10)
        self.assertEqual(p.returncode, -14)  # SIGALRM

    def test_after_a_sleep_ok_with_an_old_heartbeat_does_not_ping(self):
        old = time.time() - 3600
        os.utime(self.hb, (old, old))
        self.assertEqual(self.run_main("ok")[0], 0)


if __name__ == "__main__":
    unittest.main()
