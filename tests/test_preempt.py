"""A newer owner message cuts a digest being written (5 Nov 2026); an owner turn takes it in: test_live_messages.py.
Also: which messages came in before the last answer (#424)."""
import os, sys, threading, time, unittest

sys.path[:0] = [os.path.join(os.path.dirname(__file__), ".."), os.path.dirname(__file__)]
import relay  # noqa: E402
from test_batch_publish import Patch  # noqa: E402


class Preempt(unittest.TestCase):
    def setUp(self):
        relay.owner_buf.clear()
        relay.owner_sched[0] = False
        relay._owner_early.clear()
        self.addCleanup(relay._owner_early.clear)
        relay._owner_sent[0] = 0.0

    def test_owner_add_kills_only_the_preemptible_run_and_not_for_a_reaction(self):
        class P:
            def __init__(self, preempt):
                self.preempt, self.killed = preempt, False

            def terminate(self):
                self.killed = True

        answer, handoff = P(True), P(False)
        with Patch(enqueue=lambda k, fn: None, _procs={answer, handoff}):
            relay.owner_add("r", "👍", "reaction")
            self.assertFalse(answer.killed)
            relay.owner_add("m", "more", "")
        self.assertTrue(answer.killed)
        self.assertFalse(handoff.killed)
        relay._preempted.clear()

    def test_run_claude_raises_preempted(self):
        cfg = {"limits": {"run_timeout_seconds": 10}}
        got = []

        def run():
            relay._wk.preempt = True
            try:
                relay.run_claude(["sleep", "5"], ".", "")
            except relay.Preempted:
                got.append("cut")
            finally:
                relay._wk.preempt = False

        with Patch(CFG=cfg, enqueue=lambda k, fn: None):
            t = threading.Thread(target=run)
            t.start()
            for _ in range(50):
                if relay._procs:
                    break
                time.sleep(0.05)
            relay.owner_add("m", "new", "")
            t.join(5)
        self.assertEqual(got, ["cut"])

    def turn(self, *batch, reply="ok", sent=None):
        """owner_turn with a fake Claude -> its prompt."""
        got = []
        cfg = {"owner": {"voice_replies": False, "name": "Dan"}, "threads": {"enabled": False}}
        with Patch(CFG=cfg, OWNER="o", owner_prep=lambda m, t, mt: (t, False),
                   ask_owner_claude=lambda p: got.append(p) or reply,
                   pick_react=lambda *a: None, coordinator_send=lambda *a, **k: None):
            relay.owner_turn(None, None, None, batch=list(batch))
        return got[0]

    def test_a_message_from_before_the_answer_is_marked_as_early(self):
        early, now = [], time.time()
        cfg = {"owner": {"batch_seconds": 0}, "feedback": {"poll_seconds": 2}}
        relay._owner_sent[0] = now - 10
        relay.owner_buf[:] = [("old", "yes", "", now - 20), ("lag", "yes", "", now - 8), ("new", "yes", "", now - 5),
                              ("vote", 'ANSWER to "Send?": Yes', None, now - 20), ("r", "👍", "reaction", now - 20)]
        with Patch(CFG=cfg, limit_guard=lambda ids, fn: early.extend(sorted(relay._owner_early)), done_job=lambda k: None):
            relay.owner_drain()
        self.assertEqual(early, ["lag", "old"])
        self.assertEqual(relay._owner_early, set())

    def test_the_early_note_names_the_messages(self):
        relay._owner_early.add("m2")
        self.assertTrue(self.turn(("m1", "a", ""), ("m2", "b", "")).startswith("(#2 came in before your last answer reached Dan"))
        self.assertTrue(self.turn(("m2", "b", "")).startswith("(This message came in before"))
        self.assertNotIn("came in before", self.turn(("m3", "c", "")))

    def test_only_an_answer_that_goes_out_moves_the_sent_time(self):
        cfg = {"owner": {"name": "Dan"}, "threads": {"enabled": False}, "ui": {"auto_quote": False, "polls": False}}
        out = []
        with Patch(CFG=cfg, OWNER="o", send_text=lambda *a, **k: out.append(a[1]), mail_gate_ask=lambda: None,
                   take_watchmail=lambda a: a, send_tail=lambda *a, **k: None):
            relay.coordinator_send("@@SKIP", "hi")
            self.assertEqual((out, relay._owner_sent[0]), ([], 0.0))
            relay.coordinator_send("Shall I send it?", "hi")
        self.assertEqual(out, ["Shall I send it?"])
        self.assertGreater(relay._owner_sent[0], time.time() - 5)


if __name__ == "__main__":
    unittest.main()
