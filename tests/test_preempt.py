"""A newer owner message cuts the answer being written: one turn answers all (5 Nov 2026, like Instinct)."""
import os, sys, threading, time, unittest

sys.path[:0] = [os.path.join(os.path.dirname(__file__), ".."), os.path.dirname(__file__)]
import relay  # noqa: E402
from test_batch_publish import Patch  # noqa: E402


class Preempt(unittest.TestCase):
    def setUp(self):
        relay.owner_buf.clear()
        relay.owner_sched[0] = False
        relay._owner_cut.clear()
        relay._owner_early.clear()
        relay._owner_sent[0] = 0.0

    def test_cut_turn_goes_back_in_front_and_stays_in_flight(self):
        turns, done = [], []

        def turn(*a, batch=None):
            turns.append(batch or [a])
            if len(turns) == 1:  # the first answer is cut by the newer message
                relay.owner_buf.append(("m2", "and this", "", time.time()))
                raise relay.Preempted()

        cfg = {"owner": {"batch_seconds": 0}, "feedback": {"reactions": False}}
        with Patch(CFG=cfg, OWNER="o", enqueue=lambda k, fn: None, with_feedback=lambda c, m, s, fn: fn(),
                   owner_turn=turn, done_job=done.append):
            relay.owner_add("m1", "first", "")
            relay.owner_drain()
            self.assertEqual(done, [])  # m1 is still in flight
            self.assertEqual(relay._owner_cut, {"m1"})
            relay.owner_drain()
        self.assertEqual([m[0] for m in turns[1]], ["m1", "m2"])  # one turn, old message first
        self.assertEqual(done, ["m1", "m2"])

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

    def test_turn_after_a_cut_gets_the_cut_note(self):
        asked = []
        cfg = {"owner": {"voice_replies": False, "name": "Dan", "cut_seconds": 15}, "threads": {"enabled": False}}
        relay._owner_cut.add("m1")
        with Patch(CFG=cfg, OWNER="o", owner_prep=lambda m, t, mt: (t, False),
                   ask_owner_claude=lambda p: asked.append(p) or "ok", pick_react=lambda *a: None,
                   coordinator_send=lambda *a, **k: None):
            relay.owner_turn(None, None, None, batch=[("m1", "a", ""), ("m2", "b", "")])
            relay.owner_turn("m3", "c", "")
        self.assertTrue(asked[0].startswith(relay.CUT_NOTE))
        self.assertFalse(asked[1].startswith(relay.CUT_NOTE))
        self.assertEqual(relay._owner_cut, set())

    def test_only_a_young_run_is_cut_and_a_digest_always(self):
        class P:
            preempt = True

            def __init__(self, cut_before):
                self.cut_before, self.killed = cut_before, False

            def terminate(self):
                self.killed = True

        young, old, digest = P(time.time() + 5), P(time.time() - 1), P(None)
        with Patch(enqueue=lambda k, fn: None, _procs={young, old, digest}):
            relay.owner_add("m", "more", "")
        relay._preempted.clear()
        self.assertEqual((young.killed, old.killed, digest.killed), (True, False, True))

    def turn(self, *batch, reply="ok", sent=None):
        """owner_turn with a fake Claude -> (prompt, cut_for during the run)."""
        got = []
        cfg = {"owner": {"voice_replies": False, "name": "Dan", "cut_seconds": 15}, "threads": {"enabled": False}}
        with Patch(CFG=cfg, OWNER="o", owner_prep=lambda m, t, mt: (t, False),
                   ask_owner_claude=lambda p: got.append((p, relay._wk.cut_for)) or reply,
                   pick_react=lambda *a: None, coordinator_send=lambda *a, **k: None):
            relay.owner_turn(None, None, None, batch=list(batch))
        self.assertIsNone(relay._wk.cut_for)  # a digest after it is cut by any newer message again
        return got[0]

    def test_a_message_is_cut_at_most_once(self):
        self.assertEqual(self.turn(("m1", "a", ""))[1], 15)
        relay._owner_cut.add("m1")
        self.assertEqual(self.turn(("m1", "a", ""), ("m2", "b", ""))[1], 0)

    def test_run_claude_keeps_an_old_run_and_its_answer(self):
        cfg = {"limits": {"run_timeout_seconds": 10}}
        got = []

        def run():
            relay._wk.preempt, relay._wk.cut_for = True, 0
            try:
                got.append(relay.run_claude(["sh", "-c", "sleep 0.5; echo done"], ".", "").stdout.strip())
            finally:
                relay._wk.preempt, relay._wk.cut_for = False, None

        with Patch(CFG=cfg, enqueue=lambda k, fn: None):
            t = threading.Thread(target=run)
            t.start()
            for _ in range(50):
                if relay._procs:
                    break
                time.sleep(0.02)
            relay.owner_add("m", "new", "")
            t.join(5)
        self.assertEqual(got, ["done"])
        self.assertEqual(relay.owner_buf[0][0], "m")  # it waits for the next turn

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
        self.assertTrue(self.turn(("m1", "a", ""), ("m2", "b", ""))[0].startswith("(#2 came in before your last answer reached Dan"))
        self.assertTrue(self.turn(("m2", "b", ""))[0].startswith("(This message came in before"))
        self.assertNotIn("came in before", self.turn(("m3", "c", ""))[0])

    def test_a_message_put_back_after_a_cut_is_early_for_an_answer_in_between(self):
        early = []
        cfg = {"owner": {"batch_seconds": 0}, "feedback": {"poll_seconds": 2}}

        def cut(*a, **k):
            raise relay.Preempted()

        with Patch(CFG=cfg, OWNER="o", with_feedback=lambda c, m, s, fn: fn(), owner_turn=cut):
            relay.owner_batch([("m1", "yes do it", "")])
        relay._owner_sent[0] = time.time()  # a digest asked something before the next turn
        relay.owner_buf.append(("m2", "and this", "", time.time()))
        with Patch(CFG=cfg, limit_guard=lambda ids, fn: early.extend(sorted(relay._owner_early)), done_job=lambda k: None):
            relay.owner_drain()
        self.assertEqual(early, ["m1", "m2"])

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
