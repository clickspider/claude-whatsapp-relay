"""#395: @@REACT takes any single emoji; text or several emoji are dropped with a log line.
Run: python3 -m unittest discover tests"""
import contextlib, io, os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import relay  # noqa: E402


class AnyEmojiTests(unittest.TestCase):
    def test_single_emoji_accepted(self):
        for e in ["☕", "😋", "👍", "👍🏽", "❤️", "👨\u200d👩\u200d👧", "🏳️\u200d🌈", "🇳🇱", "1️⃣", "ℹ️", "✅", "🫶",
                  "🏴\U000E0067\U000E0062\U000E0065\U000E006E\U000E0067\U000E007F"]:
            self.assertEqual(relay.one_emoji(e), e, e)
        self.assertEqual(relay.one_emoji("❤"), "❤️")  # bare heart -> emoji form
        self.assertEqual(relay.one_emoji(" ☕ "), "☕")

    def test_rejected(self):
        for bad in ["", "ok", "👍👍", "☕ coffee", "🇳", "🇳🇱🇮🇱", "a", "1", "—", "→x", "👍\u200d", "\u2800",
                    "☕\U000E0067", "\u202e☕", "☕\x00", "©" + "\ufe0f" * 16, "\u00a6"]:
            self.assertIsNone(relay.one_emoji(bad), repr(bad))

    def test_take_react_logs_a_drop(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(relay.take_react("@@REACT: ☕\nlogged"), ("logged", "☕"))
            self.assertEqual(relay.take_react("@@REACT: done\nhi"), ("hi", None))
            self.assertEqual(relay.take_react("@@REACT: 😋\n@@REACT: 👍\nx"), ("x", "😋"))
        self.assertIn("@@REACT dropped, not one emoji: 'done'", out.getvalue())
        self.assertEqual(out.getvalue().count("dropped"), 1)


if __name__ == "__main__":
    unittest.main()
