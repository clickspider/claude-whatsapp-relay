"""#242 (Daniel 22 Nov 2026 09:32): '@@PING: <lead agent> | <text>' nudges a lead who stopped mid-intro.
Only the owner's Send vote sends it, once per lead, never a second time."""
import os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import relay  # noqa: E402
from test_batch_publish import Patch  # noqa: E402


class LeadPing(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.lead = {"name": "hob-316", "jid": "316@s.whatsapp.net", "dir": self.dir, "lead_prefix": "Hi Daniel",
                     "timezone": "Europe/Amsterdam"}
        self.contact = dict(self.lead, name="lara", jid="lara@s", lead_prefix="")
        self.sent, self.notes, self.polls, self.order = [], [], {}, []

    def patch(self, polls_on=True, poll_id="P1"):
        by = {a["name"]: (a["jid"], a) for a in (self.lead, self.contact)}
        return Patch(CFG={"ui": {"polls": polls_on}, "owner": {"name": "Owner"}, "prompts": {}}, OWNER="own@s",
                     by_name=lambda n: by.get(n, (None, None)),
                     send_text=lambda c, t, **k: (self.sent.append((c, t)), self.order.append(("send", c))),
                     agent_note=lambda n, t, dry=False: self.notes.append(t),
                     api=lambda path, body: {"message_id": poll_id},
                     polls=lambda u=None: self.polls.update(u or {}) or self.polls,
                     log_thread=lambda *x, **k: None)

    def flag(self, key):
        return relay.flag(self.lead, key)

    def test_proposal_shows_text_and_makes_one_poll(self):
        with self.patch():
            relay.ping_gate_ask("hob-316 | hey, how far along is it?")
        self.assertEqual(self.flag("pending"), "hey, how far along is it?")
        self.assertEqual(self.sent, [("own@s", "📝 Ping for hob-316 (one only, never a second):\n\nhey, how far along is it?")])
        self.assertEqual(self.polls["P1"]["kind"], "draft")
        self.assertEqual(self.polls["P1"]["draft"], relay.digest("hey, how far along is it?"))
        self.assertTrue(self.flag("ping-at"))

    def test_refused_proposals_change_nothing(self):
        cases = [("nobody | hi", "no such agent"), ("lara | hi", "not a lead agent"), ("hob-316 |  ", "no text"),
                 ("hob-316 | " + "x" * 501, "over 500")]
        for line, why in cases:
            with self.patch():
                relay.ping_gate_ask(line)
            self.assertIn(why, self.notes[-1])
        relay.flag(self.lead, "pinged", "2026-11-22 09:40")
        with self.patch():
            relay.ping_gate_ask("hob-316 | hi")
        self.assertIn("one ping only", self.notes[-1])
        relay.flag(self.lead, "pinged", "")
        relay.flag(self.lead, "pending", "old draft")
        with self.patch():
            relay.ping_gate_ask("hob-316 | hi")
        self.assertIn("already waits", self.notes[-1])
        relay.flag(self.lead, "pending", "")
        with self.patch(polls_on=False):
            relay.ping_gate_ask("hob-316 | hi")
        self.assertIn("polls are off", self.notes[-1])
        with self.patch(poll_id=None):
            relay.ping_gate_ask("hob-316 | hi")
        self.assertIsNone(self.flag("pending"))  # no poll made: nothing waits
        self.assertEqual((self.polls, [c for c, _ in self.sent if c != "own@s"]), ({}, []))

    def test_send_once_and_pinged_before_the_send(self):
        relay.flag(self.lead, "pending", "hey")
        relay.flag(self.lead, "ping-at", "2026-11-22 09:40")
        relay.flag(self.lead, "last-in", "2026-11-21 14:50")
        seen = []
        with self.patch(), Patch(send_text=lambda c, t, **k: (seen.append((c, t, self.flag("pinged"))))):
            relay.ping_send("hob-316")
            relay.ping_send("hob-316")
        self.assertEqual(seen[0][:2], ("316@s.whatsapp.net", "hey"))
        self.assertTrue(seen[0][2])  # pinged was on disk before the send
        self.assertEqual(seen[1][0], "own@s")  # the second call sends nothing to the lead
        self.assertIn("Nothing was sent", seen[1][1])
        relay.flag(self.lead, "pending", "hey again")  # a stray draft after the ping: still never a second one
        with self.patch(), Patch(send_text=lambda c, t, **k: seen.append((c, t, None))):
            relay.ping_send("hob-316")
        self.assertEqual(seen[2][0], "own@s")

    def test_not_sent_when_the_lead_wrote_after_the_proposal(self):
        for last_in in ("2026-11-22 09:41", "2026-11-22 09:40"):  # same minute counts too
            relay.flag(self.lead, "pending", "hey")
            relay.flag(self.lead, "ping-at", "2026-11-22 09:40")
            relay.flag(self.lead, "last-in", last_in)
            self.sent = []
            with self.patch():
                relay.ping_send("hob-316")
            self.assertEqual([c for c, _ in self.sent], ["own@s"])
            self.assertIn("NOT sent", self.sent[0][1])
            self.assertIsNone(self.flag("pending"))
            self.assertIsNone(self.flag("pinged"))

    def test_send_vote_on_a_lead_goes_to_ping_send(self):
        relay.flag(self.lead, "pending", "hey")
        calls = []
        rec = {"kind": "draft", "draft": relay.digest("hey"), "question": "q"}
        with self.patch(), Patch(vote_queue=lambda n, fn, v: fn(), vote_send=lambda v, send: send(),
                                 ping_send=lambda n: calls.append(("ping", n)),
                                 owner_command=lambda n, arg: calls.append(("ok", n))):
            relay.vote_job("v1", "own@s", "own@s", rec, "Send", "hob-316", self.lead["jid"], self.lead)
            relay.flag(self.contact, "pending", "hey")  # same dir in this test; a contact still uses /name ok
            relay.vote_job("v2", "own@s", "own@s", rec, "Send", "lara", self.contact["jid"], self.contact)
        self.assertEqual(calls, [("ping", "hob-316"), ("ok", "lara")])

    def test_typed_ok_never_sends_a_ping(self):
        relay.flag(self.lead, "pending", "hey")
        with self.patch():
            relay.owner_command("hob-316", "ok")
        self.assertEqual([c for c, _ in self.sent], ["own@s"])
        self.assertEqual(self.flag("pending"), "hey")

    def test_coordinator_marker_is_taken_out_of_the_answer(self):
        self.assertEqual(relay.take_contacts("hi\n@@PING: hob-316 | hey\nbye", relay.PING_RE),
                         ("hi\nbye", ["hob-316 | hey"]))
        self.assertIn("'@@PING: <lead agent name> | <the exact text>'", relay.CONTACT_RULES)

    def test_agents_cannot_write_the_ping_flags(self):
        self.assertIn("pinged", relay.STATE_FLAGS)
        self.assertIn("ping-at", relay.STATE_FLAGS)


if __name__ == "__main__":
    unittest.main()
