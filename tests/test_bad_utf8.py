"""#413: whisper printed half a Hebrew letter (22 Dec 2026) and the owner's voice note was lost.
Real child processes print the bad byte, so the real decoding runs. Run: python3 -m unittest discover tests"""
import os, sqlite3, stat, sys, tempfile, unittest, wave
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import relay  # noqa: E402
from test_config import write_cfg  # noqa: E402

# "5" + the second byte of a Hebrew letter whose first byte is missing, as in the real note
BAD = r"import sys; sys.stdin.read(); sys.stdout.buffer.write(b'before 5\x98 after'); sys.stderr.buffer.write(b'\x98')"


class BadBytes(unittest.TestCase):
    def setUp(self):
        tmp, old = tempfile.TemporaryDirectory(), (dict(relay.CFG), relay.OWNER)
        self.addCleanup(tmp.cleanup)
        self.addCleanup(lambda: (relay.CFG.clear(), relay.CFG.update(old[0]), setattr(relay, "OWNER", old[1])))
        cfg = relay.load_config(write_cfg(tmp.name, "[threads]\nenabled = false\n"))
        os.makedirs(cfg["paths"]["state_dir"], exist_ok=True)
        relay.CFG.clear(), relay.CFG.update(cfg)
        relay.OWNER = cfg["owner"]["jid"]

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

    def prompt_of(self, answer="@@TOLD\nok", told=0, threads=False, **fakes):
        sent, asked = [], []
        with mock.patch.multiple(relay, send_text=lambda chat, text, *a, **k: sent.append(text), quoted_text=lambda *a: "",
                                 owner_now=relay.datetime.datetime.now, print=lambda *a, **k: None, create=True,
                                 ask_owner_claude=lambda p: asked.append(p) or answer, **fakes), \
                mock.patch.dict(relay.CFG, {"threads": {**relay.CFG["threads"], "enabled": threads}}):
            relay.owner_turn(None, None, None, batch=[("v", "", "audio"), ("t", "ANSWER: Send", "")])
        self.assertEqual(len(asked), 1)
        self.assertIn("@@TOLD", asked[0])
        self.assertEqual(sum("send it again" in s for s in sent), told)
        self.assertNotIn("@@TOLD", "".join(sent))
        self.sent = sent
        self.assertFalse([s for s in sent if "RuntimeError" in s or "not downloaded" in s])  # no technical error to the owner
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
            with mock.patch.dict(relay.CFG, {"paths": {**relay.CFG["paths"], **paths}}):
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

    def test_the_owner_hears_about_an_unread_note_when_claude_does_not_say_it(self):
        gone = {"download": lambda *a: None}
        self.prompt_of("@@SKIP", told=1, **gone)
        self.prompt_of("Here is your answer.", told=1, **gone)
        self.prompt_of("Your voice note did not come through.\n@@TOLD", told=0, **gone)

    def test_told_takes_only_the_marker_never_the_sentence(self):
        for answer in ("@@TOLD: Your note is lost, sorry.", "Your note is lost, sorry. @@TOLD", "**@@TOLD**\nYour note is lost, sorry.",
                       "@@TO #5: do this:\n1. one\n@@TOLD\nYour note is lost, sorry."):
            with self.subTest(answer), mock.patch.multiple(relay, thread_dispatch=lambda t, x: "sent", main_log=lambda *a: None):
                self.prompt_of(answer, told=0, threads=True, download=lambda *a: None)
                self.assertEqual(self.sent, ["Your note is lost, sorry."])

        brief = "@@THREAD: Relay | Check that @@TOLD is removed in every path."  # about the marker: it stays whole
        self.assertEqual(relay.TOLD_RE.sub("\n", brief), brief)

    def test_the_sentence_is_in_the_language_of_the_last_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, sent, notes = os.path.join(tmp, "m.db"), [], []
            c = sqlite3.connect(path)
            c.execute("CREATE TABLE messages (chat_jid, is_from_me, content, media_type, timestamp)")
            say = lambda t, me=0: c.execute("INSERT INTO messages VALUES (?, ?, ?, '', (SELECT count(*) FROM messages))", (relay.OWNER, me, t))
            with mock.patch.multiple(relay, db=lambda n: sqlite3.connect(path), main_log=lambda *a: None,
                                     send_text=lambda chat, t: sent.append(t), agent_note=lambda *a: notes.append(a)):
                for who, me in (("שלום", 0), ("hi", 1), ("hello", 0), ("כן", 1)):
                    say(who, me), c.commit()
                    relay.tell_unread()
                with mock.patch.object(relay, "send_text", side_effect=OSError("bridge down")), mock.patch("builtins.print"):
                    relay.tell_unread()  # no error: the answer behind it still goes out
            c.close()
        self.assertEqual(["לא" in t for t in sent], [True, True, False, False])
        self.assertEqual(len(notes), 1)

    def test_a_partial_transcript_names_its_file(self):
        with mock.patch.multiple(relay, download=lambda *a: "/x.ogg", transcribe=lambda p: "half\n" + relay.PARTIAL, quoted_text=lambda *a: ""):
            self.assertTrue(relay.owner_prep("v", "", "audio")[0].endswith(relay.PARTIAL + " [The recording: /x.ogg]"))

    def test_a_note_to_a_thread_that_cannot_be_read(self):
        ran, said = [], []
        db = lambda n=None, **k: {"7": {"state": "review"}}
        with mock.patch.multiple(relay, threads_db=db, download=lambda *a: None, quoted_text=lambda *a: "",
                                 owner_now=relay.datetime.datetime.now, print=lambda *a, **k: None, main_log=lambda *a: None,
                                 thread_run=lambda n, p: ran.append(p), tell_unread=lambda: said.append(1), _unread_told=set(),
                                 with_feedback=lambda c, m, s, fn: fn(), enqueue_job=lambda k, fn, d: fn(), create=True), \
                mock.patch.dict(relay.CFG, {"owner": {**relay.CFG.get("owner", {}), "name": "Sam"},
                                            "threads": {**relay.CFG.get("threads", {}), "enabled": True}}):
            for _ in range(2):  # the second = the same job again
                relay.thread_route("m1", "#7 look at this", "image")
        self.assertEqual((len(ran), len(said)), (2, 1))
        self.assertIn("could not read", ran[0])

    def test_a_cut_character_in_the_transcript_never_stops_the_owner_chat(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"HOME": home}):
            d = os.path.join(home, ".claude", "projects", relay.re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(home)))
            os.makedirs(d)
            with open(os.path.join(d, "s.jsonl"), "wb") as f:
                f.write(b'{"message": {"usage": {"input_tokens": 7}}}\n{"x": "\xd7')
            self.assertEqual(relay.context_tokens("s", home), 7)


if __name__ == "__main__":
    unittest.main()
