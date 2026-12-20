"""#395: @@REACT takes any single emoji; text or several emoji are dropped with a log line."""
import os, sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import relay  # noqa: E402


def test_one_emoji():
    ok = ["☕", "😋", "👍", "👍🏽", "❤️", "👨\u200d👩\u200d👧", "🏳️\u200d🌈", "🇳🇱", "1️⃣", "🏴\U000E0067\U000E0062\U000E0065\U000E006E\U000E0067\U000E007F", "✅", "🫶"]
    for e in ok:
        assert relay.one_emoji(e) == e, e
    assert relay.one_emoji("❤") == "❤️"  # bare heart -> emoji form
    assert relay.one_emoji(" ☕ ") == "☕"
    for bad in ["", "ok", "👍👍", "☕ coffee", "🇳", "🇳🇱🇮🇱", "a", "1", "—", "→x", "👍\u200d"]:
        assert relay.one_emoji(bad) is None, bad


def test_take_react(capsys=None):
    assert relay.take_react("@@REACT: ☕\nlogged") == ("logged", "☕")
    assert relay.take_react("@@REACT: done\nhi") == ("hi", None)
    assert relay.take_react("@@REACT: 😋\n@@REACT: 👍\nx") == ("x", "😋")


if __name__ == "__main__":
    test_one_emoji(); test_take_react(); print("ok")
