"""@@ANSWERED (#423): the coordinator closes its own question when the owner answered it in writing."""
import json, os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import relay  # noqa: E402
from test_batch_publish import Patch  # noqa: E402

O = "o@s.whatsapp.net"
A, B = "3EB0000000000000AAAA01", "3EB0000000000000BBBB02"
GATES = ("mailgate", "contactgate", "configgate", "ping", "news", "draft")


class Answered(unittest.TestCase):
    HEAD = "OPEN POLLS (answered in writing or replaced? close with '@@ANSWERED: <id> <id> | <why>'"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sent, self.notes, self.votes = [], [], []
        cfg = {"paths": {"state_dir": self.tmp.name}, "ui": {"polls": True}, "agents": [], "owner": {"name": "Owner"},
               "bridge": {"store": self.tmp.name}, "threads": {"enabled": False}}
        p = Patch(CFG=cfg, OWNER=O, send_text=lambda c, t, quote=None: self.sent.append((c, t)),
                  agent_note=lambda n, t, dry=False: self.notes.append(t),
                  owner_add=lambda m, t, mt: self.votes.append(t))
        p.__enter__()
        self.addCleanup(p.__exit__, None, None, None)
        relay.polls({A: {"kind": "ask", "chat": O, "question": "Joe?"}, B: {"kind": "ask", "chat": O, "question": "Fuel?"}})

    def test_closes_and_a_late_tap_does_nothing(self):
        out = relay.take_answered("Done.\n@@ANSWERED: AAAA01 | he said no\nMore.")
        self.assertEqual(out.split(), ["Done.", "More."])
        self.assertEqual(relay.polls()[A]["closed"], "he said no")
        self.assertEqual(list(relay.open_asks()), [B])
        relay.on_vote("V1", O, "o", A, "Yes")
        self.assertEqual(self.votes, [])
        self.assertIn("already closed", self.sent[-1][1])
        relay.on_vote("V2", O, "o", B, "Yes")  # the other one still works
        self.assertEqual(self.votes, ['ANSWER to "Fuel?": Yes'])

    def test_a_removed_tap_or_a_stranger_gets_no_line(self):
        relay.take_answered("@@ANSWERED: AAAA01")
        relay.on_vote("V1", O, "o", A, "(none)")
        relay.on_vote("V2", "x@s.whatsapp.net", "x", A, "Yes")
        self.assertEqual((self.sent, self.votes), ([], []))

    def test_more_ids_and_full_id(self):
        relay.take_answered(f"@@ANSWERED: [aaaa01], {B} | old")
        self.assertEqual(relay.open_asks(), {})
        self.assertEqual(self.notes, [])

    def test_never_closes_an_approval_or_an_agents_or_a_contacts_poll(self):
        rows = {f"3EB0CCCC0{i}": {"kind": k, "chat": O, "question": k} for i, k in enumerate(GATES)}
        rows["3EB0DDDD01"] = {"kind": "ask", "chat": O, "question": "mom asks: x", "agent": "mom"}
        rows["3EB0DDDD02"] = {"kind": "ask", "chat": "c@s.whatsapp.net", "question": "x"}
        relay.polls(rows)
        relay.take_answered("@@ANSWERED: " + " ".join(rows) + " | yes, send")
        for k, r in rows.items():
            self.assertEqual(relay.polls()[k], r)
            self.assertIn(k, self.notes[0])
            self.assertNotIn(r["question"], relay.ask_list().splitlines())
        self.assertEqual(len(self.notes), 1)

    def test_unknown_ambiguous_or_missing_id_closes_nothing(self):
        relay.polls({"3EB0111111AAAA01": {"kind": "mailgate", "chat": O, "question": "mail"}})
        relay.take_answered("@@ANSWERED: AAAA01 | two polls end like this")
        relay.take_answered("@@ANSWERED: FFFFFF")
        relay.take_answered("@@ANSWERED: the Joe one")
        relay.take_answered("@@ANSWERED: BBB02 | too short")
        self.assertEqual(list(relay.open_asks()), [A, B])
        self.assertEqual(len(self.notes), 4)

    def test_a_vote_that_came_first_stays_and_makes_no_noise(self):
        relay.on_vote("V1", O, "o", A, "Yes")
        relay.take_answered("@@ANSWERED: AAAA01 | yes")
        self.assertNotIn("closed", relay.polls()[A])
        self.assertEqual(self.notes, [])

    def test_a_close_between_the_read_and_the_mark_of_a_tap_wins(self):  # review F1
        real = relay.inflight
        def late(key, rec=None):
            if rec:
                relay.take_answered("@@ANSWERED: AAAA01 | no")
            return real(key, rec) if rec else real(key)
        with Patch(inflight=late):
            relay.on_vote("V1", O, "o", A, "Yes")
        self.assertEqual(self.votes, [])
        self.assertIn("already closed", self.sent[-1][1])
        self.assertNotIn("V1", relay._inflight)

    def test_a_tap_between_the_read_and_the_close_wins(self):  # review F1
        real = relay.open_asks
        def late():
            out = real()
            relay.on_vote("V1", O, "o", A, "Yes")
            return out
        with Patch(open_asks=late):
            relay.take_answered("@@ANSWERED: AAAA01 | no")
        self.assertEqual(self.votes, ['ANSWER to "Joe?": Yes'])
        self.assertNotIn("closed", relay.polls()[A])

    def test_a_tap_on_a_poll_that_just_fell_off_the_list_still_runs(self):  # review R2-1
        real = relay.inflight
        def late(key, rec=None):
            if rec:
                relay.write(relay.st("polls.json"), "{}")
            return real(key, rec) if rec else real(key)
        with Patch(inflight=late):
            relay.on_vote("V1", O, "o", A, "Yes")
        self.assertEqual(self.votes, ['ANSWER to "Joe?": Yes'])

    def test_a_failed_write_never_stops_the_answer(self):  # review F7
        def boom(*a, **k):
            raise OSError("disk full")
        with Patch(poll_finish=boom):
            self.assertEqual(relay.take_answered("Hi\n@@ANSWERED: AAAA01"), "Hi")
        self.assertIn("disk full", self.notes[0])

    def test_a_marker_in_a_draft_stays_text(self):  # review F2, F6
        text = "@@DRAFT\nhi\n@@ANSWERED: AAAA01 | x\nbye\n@@END"
        self.assertFalse(relay.silent(text))
        relay.coordinator_send(text, "")
        self.assertIn("@@ANSWERED: AAAA01", self.sent[0][1])
        self.assertIn(A, relay.open_asks())

    def test_a_close_is_on_the_timeline(self):  # review F3
        logs = []
        relay.CFG["threads"]["enabled"] = True
        with Patch(main_log=lambda who, t: logs.append((who, t))):
            relay.take_answered("@@ANSWERED: AAAA01 | he said no")
        self.assertEqual(logs, [("COORDINATOR", 'Polls closed without a tap: "Joe?" (he said no)')])

    def test_the_line_ends_a_note_above_it(self):
        rest, notes = relay.take_thread_markers(relay.take_answered("@@TO #5: do this:\n1. x\n@@ANSWERED: AAAA01 | y\nOwner text"))
        self.assertEqual((rest, notes), ("Owner text", [("to", "5", "do this:\n1. x")]))

    def test_list_is_short_and_newest(self):
        self.assertEqual(relay.ask_list(), self.HEAD + "):\n[AAAA01] Joe?\n[BBBB02] Fuel?\n\n")
        relay.polls({f"3EB0EEEE{i:02d}": {"kind": "ask", "chat": O, "question": f"q{i}"} for i in range(20)})
        lines = relay.ask_list().strip().splitlines()
        self.assertEqual((lines[0], len(lines), lines[-1]), (self.HEAD + "; 7 older ones not shown):", 16, "[EEEE19] q19"))
        relay.CFG["ui"]["polls"] = False
        self.assertEqual(relay.ask_list(), "")


if __name__ == "__main__":
    unittest.main()
