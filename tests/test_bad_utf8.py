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

    def prompt_of(self, **fakes):
        sent, asked = [], []
        with mock.patch.multiple(relay, send_text=lambda chat, text, *a, **k: sent.append(text), quoted_text=lambda *a: "",
                                 owner_now=relay.datetime.datetime.now, print=lambda *a, **k: None, create=True,
                                 ask_owner_claude=lambda p: asked.append(p) or "@@SKIP", **fakes), \
                mock.patch.dict(relay.CFG, {"owner": {**relay.CFG.get("owner", {}), "name": "Sam", "voice_replies": False},
                                            "threads": {**relay.CFG.get("threads", {}), "enabled": False}}):
            try:
                relay.owner_turn(None, None, None, batch=[("v", "", "audio"), ("t", "ANSWER: Send", "")])
            except Exception:  # the delivery after the run needs a full config; the prompt is what counts here
                if not asked:
                    raise
        self.assertEqual(len(asked), 1)
        self.assertFalse([s for s in sent if "RuntimeError" in s or "not read" in s])  # no technical error to the owner
        self.assertIn("ANSWER: Send", asked[0])  # the message sent with it is not lost
        return asked[0]

    def test_an_unread_note_reaches_claude_with_its_file_and_reason(self):
        def fail(*a):
            raise RuntimeError("it broke")
        got = self.prompt_of(download=lambda *a: "/x.ogg", transcribe=fail)
        self.assertIn("File: /x.ogg. Message ID: v. Reason: RuntimeError: it broke.", got)
        self.assertNotIn("(voice note, transcribed)", got)
        self.assertIn("Reason: no words found in it", self.prompt_of(download=lambda *a: "/x.ogg", transcribe=lambda p: ""))
        self.assertIn("File: not downloaded. Message ID: v. Reason: RuntimeError: it broke.", self.prompt_of(download=fail))
        self.assertIn("Reason: the bridge gave no file", self.prompt_of(download=lambda *a: None))

    def test_a_whisper_that_dies_halfway_is_no_whole_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            whisper = os.path.join(tmp, "whisper")
            with open(whisper, "w") as f:
                f.write("#!/bin/sh\necho first half\nexit 1\n")
            os.chmod(whisper, 0o700)
            paths = {"ffmpeg": "/usr/bin/true", "whisper_cli": whisper, "whisper_model": "m", "whisper_model_he": "",
                     "whisper_language": "auto", "whisper_prompt_he": "", "whisper_fixes": {}}
            with mock.patch.dict(relay.CFG, {"paths": paths}):
                got = self.prompt_of(download=lambda *a: "/x.ogg")
                with mock.patch.object(relay, "download", return_value="/x.ogg"), mock.patch("builtins.print"):
                    contact = relay.media_text({}, "c", "v", "", "audio")
        self.assertIn("Reason: whisper failed, exit code 1.", got)
        self.assertNotIn("first half", got)
        self.assertEqual(contact, "(sent a voice note that could not be transcribed)")

    def test_an_unread_image_keeps_its_caption(self):
        with mock.patch.multiple(relay, download=lambda *a: None, quoted_text=lambda *a: "", print=lambda *a, **k: None,
                                 owner_now=relay.datetime.datetime.now, create=True), \
                mock.patch.dict(relay.CFG, {"owner": {**relay.CFG.get("owner", {}), "name": "Sam"}}):
            text, voice = relay.owner_prep("i", "is this the right one?", "image")
        self.assertIn("could not read", text)
        self.assertTrue(text.endswith("\nis this the right one?"))
        self.assertFalse(voice)

    def test_a_cut_character_in_the_transcript_never_stops_the_owner_chat(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"HOME": home}):
            d = os.path.join(home, ".claude", "projects", relay.re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(home)))
            os.makedirs(d)
            with open(os.path.join(d, "s.jsonl"), "wb") as f:
                f.write(b'{"message": {"usage": {"input_tokens": 7}}}\n{"x": "\xd7')
            self.assertEqual(relay.context_tokens("s", home), 7)


if __name__ == "__main__":
    unittest.main()
