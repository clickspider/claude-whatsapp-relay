"""#413: whisper printed half a Hebrew letter (22 Dec 2026) and the owner's voice note was lost.
Real child processes print the bad byte, so the real decoding runs. Run: python3 -m unittest discover tests"""
import os, stat, sys, tempfile, unittest, wave
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import relay  # noqa: E402

# "5" + the second byte of a Hebrew letter whose first byte is missing, as in the real note
BAD = r"import sys; sys.stdin.read(); sys.stdout.buffer.write(b'before 5\x98 after'); sys.stderr.buffer.write(b'\x98')"


class BadBytes(unittest.TestCase):
    def test_run_claude_keeps_the_answer(self):
        """The run may already have sent a mail: its answer must arrive, never an error that asks for a re-run."""
        with mock.patch.dict(relay.CFG, {"limits": {"run_timeout_seconds": 20}}):
            for prompt in ("hi", "hi \ud83d"):  # the second: half an emoji in the prompt
                with self.subTest(prompt=ascii(prompt)):
                    r = relay.run_claude([sys.executable, "-c", BAD], ".", prompt)
                    self.assertEqual(r.stdout, "before 5\ufffd after")

    def test_transcribe_keeps_the_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            def tool(name, code):
                path = os.path.join(tmp, name)
                with open(path, "w") as f:
                    f.write(f"#!{sys.executable}\n{code}\n")
                os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
                return path
            wav = os.path.join(tmp, "src.wav")
            with wave.open(wav, "wb") as w:
                w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
                w.writeframes(b"\0\0" * 16000)
            he = tool("he.bin", "")
            ffmpeg = tool("ffmpeg", "import shutil, sys\nsys.stderr.buffer.write(b'\\x98')\n"
                                    f"if '-af' not in sys.argv: shutil.copy({wav!r}, sys.argv[-1])")
            whisper = tool("whisper", "import sys\nif '-dl' in sys.argv:\n"
                                      "    sys.stderr.buffer.write(b'\\x98 auto-detected language: he (p = 0.99)')\n"
                                      "else:\n    sys.stdout.buffer.write(b'before 5\\x98 after')")
            paths = {"ffmpeg": ffmpeg, "whisper_cli": whisper, "whisper_model": "main.bin", "whisper_model_he": he,
                     "whisper_language": "auto", "whisper_prompt_he": "", "whisper_fixes": {}}
            with mock.patch.dict(relay.CFG, {"paths": paths}), mock.patch("builtins.print") as log:
                self.assertEqual(relay.transcribe(wav), "before 5\ufffd after")
            log.assert_not_called()  # the language split itself worked, no fallback

    def test_a_failed_note_never_drops_the_messages_with_it(self):
        sent, asked = [], []
        with mock.patch.object(relay, "download", return_value="/x.ogg"), \
                mock.patch.object(relay, "transcribe", side_effect=RuntimeError("whisper broke")), \
                mock.patch.object(relay, "send_text", lambda chat, text, *a, **k: sent.append(text)), \
                mock.patch.object(relay, "quoted_text", return_value=""), \
                mock.patch.object(relay, "owner_now", relay.datetime.datetime.now), \
                mock.patch.object(relay, "ask_owner_claude", lambda p: asked.append(p) or "@@SKIP"), \
                mock.patch.dict(relay.CFG, {"owner": {**relay.CFG.get("owner", {}), "name": "Sam", "voice_replies": False},
                                            "threads": {**relay.CFG.get("threads", {}), "enabled": False}}):
            try:
                relay.owner_turn(None, None, None, batch=[("v", "", "audio"), ("t", "ANSWER: Send", "")])
            except Exception:  # the delivery after the run needs a full config; the prompt is what counts here
                if not asked:
                    raise
        self.assertEqual(len([s for s in sent if "voice note" in s]), 1)
        self.assertEqual(len(asked), 1)
        self.assertIn("ANSWER: Send", asked[0])


if __name__ == "__main__":
    unittest.main()
