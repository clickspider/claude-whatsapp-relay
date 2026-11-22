"""#242 (Daniel 22 Nov 2026 09:32): '@@PING: <lead's agent> | <text>' nudges a lead who stopped mid-intro.
Only the owner's Send vote sends it, once per lead, never a second time. Fixtures come from load_config and
relay.lead_agent (r1 N5): the template has jid "" and lead_prefix; a lead's agent has a jid and lead_of."""
import os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import relay  # noqa: E402
from test_batch_publish import Patch  # noqa: E402
from test_config import write_cfg  # noqa: E402
from test_leads import HOB  # noqa: E402

LEAD_JID = "31612345678@s.whatsapp.net"


class LeadPing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        for n in ("hob", "bob"):
            os.makedirs(os.path.join(self.tmp.name, "agents", n))
            with open(os.path.join(self.tmp.name, "agents", n, "RULES.md"), "w") as f:
                f.write(f"{n} rules")
        self.cfg = relay.load_config(write_cfg(self.tmp.name, HOB))
        self.cfg["paths"]["state_dir"] = self.tmp.name
        self.cfg["ui"]["polls"] = True
        self.hob = next(a for a in self.cfg["agents"] if a["name"] == "hob")
        self.assertEqual(relay.validate(self.cfg)[0], [])  # the template as the config allows it
        self.lead = relay.lead_agent(self.hob, LEAD_JID, "31612345678")  # a lead's agent, as the relay builds it
        self.cfg["agents"].append(self.lead)
        self.sent, self.notes, self.polls, self.logs = [], [], {}, []

    def tearDown(self):
        self.tmp.cleanup()

    def patch(self, poll_id="P1", **kw):
        base = dict(CFG=self.cfg, OWNER="own@s",
                    send_text=lambda c, t, **k: self.sent.append((c, t, relay.flag(self.lead, "pinged"))),
                    agent_note=lambda n, t, dry=False: self.notes.append(t),
                    api=lambda path, body: {"message_id": poll_id},
                    polls=lambda u=None: self.polls.update(u or {}) or self.polls,
                    log_thread=lambda a, who, text, *x, **k: self.logs.append((who, len(self.sent))))
        return Patch(**(base | kw))

    def flag(self, key):
        return relay.flag(self.lead, key)

    def propose(self, text="hey, how far along is it?", **kw):
        with self.patch(**kw):
            relay.ping_gate_ask(f"{self.lead['name']} | {text}")

    def vote(self, choice="Send", poll="P1"):
        with self.patch(vote_queue=lambda n, fn, v: fn(), vote_send=lambda v, send: send()):
            relay.vote_job("v1", "own@s", "own@s", self.polls[poll], choice, self.lead["name"],
                           self.lead["jid"], self.lead)

    def to_lead(self):
        return [t for c, t, _ in self.sent if c == LEAD_JID]

    def test_the_lead_gets_it_once_and_the_template_never(self):
        with self.patch():
            relay.ping_gate_ask("hob | hey")
        self.assertIn("not a lead's own agent", self.notes[-1])
        self.propose()
        self.assertEqual(self.polls["P1"]["kind"], "ping")
        self.assertEqual(self.sent[-1][:2], ("own@s", "📝 Ping for hob-31612345678 (one only, never a second):\n\n"
                                                      "hey, how far along is it?"))
        self.vote()
        self.assertEqual(self.to_lead(), ["hey, how far along is it?"])
        self.assertTrue(self.sent[-1][2])  # 'pinged' was on disk before the send
        self.assertEqual(self.logs[-1], ("AGENT (ping, sent after Owner's vote)", len(self.sent)))  # N4: logged after
        self.propose(poll_id="P2")
        self.assertIn("one ping only", self.notes[-1])
        self.assertNotIn("P2", self.polls)
        relay.flag(self.lead, "ping", "stray")  # a slot that came back anyway: still never a second send
        with self.patch():
            relay.ping_send(self.lead["name"], relay.digest("stray"))
        self.assertEqual(len(self.to_lead()), 1)

    def test_a_typed_ok_never_sends_a_ping(self):
        self.propose()
        with self.patch():
            relay.owner_command(self.lead["name"], "ok")
        self.assertEqual(self.to_lead(), [])
        self.assertEqual(self.flag("ping"), "hey, how far along is it?")

    def test_drop_and_a_changed_text_send_nothing(self):
        self.propose()
        self.vote("Drop")
        self.assertEqual((self.to_lead(), self.flag("ping")), ([], None))
        self.propose("first", poll_id="P1")
        relay.flag(self.lead, "ping", "second")  # the slot changed after the vote was asked
        self.vote()
        self.assertEqual(self.to_lead(), [])
        self.assertIn("not waiting any more", self.sent[-1][1])
        with self.patch():
            relay.ping_send(self.lead["name"], relay.digest("first"))  # the queued job re-checks the hash
        self.assertEqual(self.to_lead(), [])
        self.assertIsNone(self.flag("pinged"))

    def test_refused_proposals_change_nothing(self):
        for line, why in (("nobody | hi", "no such agent"), ("bob | hi", "not a lead's own agent"),
                          (f"{self.lead['name']} |  ", "no text"), (f"{self.lead['name']} | " + "x" * 501, "over 500")):
            with self.patch():
                relay.ping_gate_ask(line)
            self.assertIn(why, self.notes[-1])
        self.cfg["ui"]["polls"] = False
        self.propose()
        self.assertIn("polls are off", self.notes[-1])
        self.cfg["ui"]["polls"] = True
        self.propose(poll_id=None)
        self.assertIsNone(self.flag("ping"))  # no poll made: nothing waits
        self.assertEqual((self.polls, self.to_lead()), ({}, []))

    def test_backslash_n_in_the_marker_is_a_new_line(self):  # Daniel 22 Nov 19:03: points on their own lines
        self.propose("hey Sam\\n\\n1) one\\n2) two")
        text = "hey Sam\n\n1) one\n2) two"
        self.assertEqual(self.flag("ping"), text)
        self.assertTrue(self.sent[-1][1].endswith(text))  # the owner sees it as it will go out
        self.vote()
        self.assertEqual(self.to_lead(), [text])
        self.assertIn("Write \\n for a new line", relay.CONTACT_RULES)

    def test_the_cap_counts_after_the_new_lines(self):  # newline review N2
        self.propose("x" * 499 + "\\n", poll_id="P1")  # 501 raw, 499 after the replace and strip
        self.assertIn("P1", self.polls)

    def test_slot_is_written_before_the_poll(self):  # r2 N2
        seen = []
        self.propose(api=lambda path, body: seen.append(self.flag("ping")) or {"message_id": "P1"})
        self.assertEqual(seen, ["hey, how far along is it?"])

    def test_one_waiting_ping_blocks_a_second_but_a_stale_slot_does_not(self):
        self.propose()
        self.propose("again", poll_id="P2")
        self.assertIn("already waits", self.notes[-1])
        self.polls.clear()  # r1 N1: a crash after the slot and before the poll record; r2 N1: other records stay
        self.polls.update({"A": {"kind": "ping", "agent": self.lead["name"], "done": True},
                           "B": {"kind": "ping", "agent": "hob-999"}, "C": {"kind": "ask", "agent": self.lead["name"]}})
        self.propose("again", poll_id="P3")
        self.assertEqual(self.flag("ping"), "again")
        self.assertIn("P3", self.polls)

    def test_not_sent_when_the_lead_wrote_after_the_proposal(self):
        for last_in in ("2099-01-01 00:00", None):  # None: same minute as the proposal counts too
            self.propose(poll_id="P1")
            relay.flag(self.lead, "last-in", last_in or self.flag("ping-at"))
            self.sent = []
            self.vote()
            self.assertEqual(self.to_lead(), [])
            self.assertIn("NOT sent", self.sent[-1][1])
            self.assertEqual((self.flag("ping"), self.flag("pinged")), (None, None))
            relay.flag(self.lead, "last-in", "")

    def test_coordinator_send_hands_the_line_to_the_gate(self):  # r1 N2
        got, out = [], []
        self.cfg["threads"]["enabled"] = False
        with self.patch(ping_gate_ask=got.append, mail_gate_ask=lambda: None,
                        send_text=lambda c, t, **k: out.append(t), mark_sending=lambda *x: None):
            relay.coordinator_send(f"done\n@@PING: {self.lead['name']} | hey", "x")
        self.assertEqual(got, [f"{self.lead['name']} | hey"])
        self.assertEqual(out, ["done"])
        self.assertIn("'@@PING: <the lead's agent, <template>-<number>> | <the exact text>'", relay.CONTACT_RULES)

    def test_agents_cannot_write_the_ping_flags(self):
        denies = relay.agent_write_denies(self.lead)  # r2 N3: the list, not a joined string ("ping" is in "ping-at")
        for f in ("ping", "ping-at", "pinged"):
            self.assertIn(f"Write(/{os.path.join(self.lead['dir'], f)})", denies)


if __name__ == "__main__":
    unittest.main()
