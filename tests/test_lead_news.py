"""Daniel 2 Dec 2026 15:07: '@@NEWS: <lead's agent>, ... | <text>' tells leads a change (no evening today).
One owner Send vote sends the same text to each lead; no once-per-lead limit; Drop sends nothing."""
import os, sys, tempfile, time, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import relay  # noqa: E402
from test_batch_publish import Patch  # noqa: E402
from test_config import write_cfg  # noqa: E402
from test_leads import HOB  # noqa: E402

J1, J2 = "31612345678@s.whatsapp.net", "31687654321@s.whatsapp.net"


class LeadNews(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        for n in ("hob", "bob"):
            os.makedirs(os.path.join(self.tmp.name, "agents", n))
            with open(os.path.join(self.tmp.name, "agents", n, "RULES.md"), "w") as f:
                f.write(f"{n} rules")
        self.cfg = relay.load_config(write_cfg(self.tmp.name, HOB))
        self.cfg["paths"]["state_dir"] = self.tmp.name
        self.cfg["ui"]["polls"] = True
        hob = next(a for a in self.cfg["agents"] if a["name"] == "hob")
        self.l1 = relay.lead_agent(hob, J1, "31612345678")
        self.l2 = relay.lead_agent(hob, J2, "31687654321")
        self.cfg["agents"] += [self.l1, self.l2]
        self.sent, self.notes, self.polls, self.logs, self.added = [], [], {}, [], []

    def tearDown(self):
        self.tmp.cleanup()

    def patch(self, poll_id="P1", **kw):
        base = dict(CFG=self.cfg, OWNER="own@s",
                    send_text=lambda c, t, **k: self.sent.append((c, t)),
                    agent_note=lambda n, t, dry=False: self.notes.append(t),
                    api=lambda path, body: {"message_id": poll_id},
                    polls=lambda u=None: self.polls.update(u or {}) or self.polls,
                    log_thread=lambda a, who, text, *x, **k: self.logs.append((a["name"], who)),
                    owner_add=lambda mid, content, media: self.added.append(content),
                    vote_send=lambda v, send: send())
        return Patch(**(base | kw))

    def propose(self, line, **kw):
        with self.patch(**kw):
            relay.news_gate_ask(line)

    def vote(self, choice="Send", poll="P1"):
        with self.patch():
            relay.vote_job("v1", "own@s", "own@s", self.polls[poll], choice, "", None, None)

    def to(self, jid):
        return [t for c, t in self.sent if c == jid]

    def test_one_vote_sends_the_same_text_to_each_lead(self):
        relay.flag(self.l1, "pinged", "2026-11-22 19:18")  # its one ping is used: news still goes out
        self.propose(f"{self.l1['name']}, {self.l2['name']}, {self.l1['name']} | no session today\\nnew dates soon")
        rec = self.polls["P1"]
        self.assertEqual((rec["kind"], rec["agents"]), ("news", [self.l1["name"], self.l2["name"]]))  # deduped
        self.assertIn("📣 News for 2 lead(s)", self.sent[-1][1])
        self.assertEqual((self.to(J1), self.to(J2)), ([], []))  # nothing before the vote
        self.vote()
        self.assertEqual((self.to(J1), self.to(J2)), (["no session today\nnew dates soon"],) * 2)
        self.assertEqual([n for n, _ in self.logs], [self.l1["name"], self.l2["name"]])
        self.assertIn("News sent to 2", self.sent[-1][1])
        self.assertEqual(self.added, [f"ANSWER to \"{rec['question']}\": Send"])

    def test_drop_sends_nothing(self):
        self.propose(f"{self.l1['name']} | hey")
        self.vote("Drop")
        self.assertEqual(self.to(J1), [])
        self.assertIn("Dropped", self.sent[-1][1])

    def test_bad_proposals_make_no_poll(self):
        for line, err in ((f"hob | hey", "not a lead's own agent"), (f"{self.l1['name']} | ", "no text"),
                          (f"{self.l1['name']} | " + "x" * 501, "over 500"), (" | hey", "no lead named"),
                          (",".join([self.l1["name"]] * 1 + [f"hob-{i}" for i in range(21)]) + " | hey", "not a lead")):
            self.notes = []
            self.propose(line)
            self.assertIn(err, self.notes[-1])
        self.assertEqual(self.polls, {})

    def test_a_changed_record_never_sends(self):
        self.propose(f"{self.l1['name']} | hey")
        self.polls["P1"]["text"] = "something else"
        self.vote()
        self.assertEqual(self.to(J1), [])
        self.assertIn("not waiting", self.sent[-1][1])

    def test_a_lead_gone_since_does_not_stop_the_rest(self):
        self.propose(f"{self.l1['name']}, {self.l2['name']} | hey")
        self.cfg["agents"].remove(self.l1)
        self.vote()
        self.assertEqual((self.to(J1), self.to(J2)), ([], ["hey"]))
        self.assertIn(f"NOT sent to: {self.l1['name']}", self.sent[-1][1])

    def test_coordinator_send_hands_the_line_to_the_gate(self):
        got, out = [], []
        self.cfg["threads"]["enabled"] = False
        with self.patch(news_gate_ask=got.append, mail_gate_ask=lambda: None,
                        send_text=lambda c, t, **k: out.append(t), mark_sending=lambda *x: None):
            relay.coordinator_send(f"done\n@@NEWS: {self.l1['name']}, {self.l2['name']} | hey", "x")
        self.assertEqual(got, [f"{self.l1['name']}, {self.l2['name']} | hey"])
        self.assertEqual(out, ["done"])
        self.assertIn("'@@NEWS: <lead's agent>, <lead's agent>, ... | <the exact text>'", relay.CONTACT_RULES)

    def test_cap_polls_off_and_poll_failure_make_no_send(self):
        hob = next(a for a in self.cfg["agents"] if a["name"] == "hob")
        many = [relay.lead_agent(hob, f"3160000{i:04d}@s.whatsapp.net", f"3160000{i:04d}") for i in range(21)]
        self.cfg["agents"] += many
        self.propose(",".join(a["name"] for a in many) + " | hey")
        self.assertIn("more than 20 leads", self.notes[-1])
        self.cfg["ui"]["polls"] = False
        self.propose(f"{self.l1['name']} | hey")
        self.assertIn("polls are off", self.notes[-1])
        self.cfg["ui"]["polls"] = True
        self.propose(f"{self.l1['name']} | hey", api=lambda path, body: {})
        self.assertIn("could not make the poll", self.sent[-1][1])
        self.assertEqual((self.polls, self.to(J1)), ({}, []))

    def test_a_send_error_is_unknown_not_not_sent(self):  # review N2
        self.propose(f"{self.l1['name']}, {self.l2['name']} | hey")
        def flaky(c, t, **k):
            if c == J1:
                raise TimeoutError("bridge")
            self.sent.append((c, t))
        with self.patch(send_text=flaky):
            relay.vote_job("v1", "own@s", "own@s", self.polls["P1"], "Send", "", None, None)
        self.assertEqual(self.to(J2), ["hey"])
        self.assertIn(f"Unknown, maybe sent (do not send again): {self.l1['name']}", self.sent[-1][1])
        self.assertNotIn("NOT sent", self.sent[-1][1])

    def test_a_second_send_of_the_same_poll_never_goes_out(self):  # review N1, the guard itself
        self.propose(f"{self.l1['name']} | hey")
        self.vote()
        with self.patch():
            relay.news_send(self.polls["P1"])
        self.assertEqual(self.to(J1), ["hey"])
        self.assertIn("went out already", self.sent[-1][1])

    def real(self, **kw):  # review N1 repro: the real on_vote, polls and inflight
        base = dict(CFG=self.cfg, OWNER="own@s",
                    send_text=lambda c, t, **k: self.sent.append((c, t)),
                    agent_note=lambda n, t, dry=False: self.notes.append(t),
                    api=lambda path, body: {"message_id": "P1"},
                    log_thread=lambda a, who, text, *x, **k: None,
                    owner_add=lambda mid, content, media: (relay._claimed.add(mid), self.added.append(content)),
                    main_log=lambda *a, **k: None, digest_soon=lambda: None)
        return Patch(**(base | kw))

    def test_limit_park_never_replays_the_news(self):
        with self.real():
            relay.news_gate_ask(f"{self.l1['name']}, {self.l2['name']} | no evening today")
            relay.on_vote("V1", "own@s", "own@s", "P1", "Send")
            self.assertEqual((self.to(J1), self.to(J2)), (["no evening today"],) * 2)

            def coord():  # the coordinator's ANSWER turn hits the usage limit
                raise relay.ClaudeLimit("21:50", at=time.time() - 10)
            try:
                relay.limit_guard(["V1"], coord)
            except relay.ClaudeLimit:
                pass
            relay.resume_parked(now=time.time() + 10_000)
        self.assertEqual((len(self.to(J1)), len(self.to(J2))), (1, 1))

    def test_restart_after_send_does_not_replay(self):
        with self.real():
            relay.news_gate_ask(f"{self.l1['name']} | hey")
            relay.on_vote("V2", "own@s", "own@s", "P1", "Send")
            old = dict(relay._inflight)
            relay._inflight.clear()
            relay._claimed.clear()
            relay.write(relay.st("inflight.json"), relay.json.dumps(old))
            relay.resume_jobs()
        self.assertEqual(len(self.to(J1)), 1)

    def test_a_changed_tap_after_send_hears_the_poll_is_closed(self):  # review N6
        with self.real():
            relay.news_gate_ask(f"{self.l1['name']} | hey")
            relay.on_vote("V3", "own@s", "own@s", "P1", "Send")
            relay.on_vote("V4", "own@s", "own@s", "P1", "Drop")
        self.assertEqual(self.to(J1), ["hey"])
        self.assertIn("That poll is closed", self.sent[-1][1])

    def test_a_stopped_vote_sends_nothing(self):  # review r2 N5a: the real vote_send honours /stop
        self.propose(f"{self.l1['name']} | hey")
        relay._stopped_votes.add("v9")
        try:
            with self.patch(vote_send=relay.vote_send, mark_sending=lambda *x: None):
                relay.vote_job("v9", "own@s", "own@s", self.polls["P1"], "Send", "", None, None)
        finally:
            relay._stopped_votes.discard("v9")
        self.assertEqual(self.to(J1), [])

    def test_a_lead_without_a_chat_since_is_skipped(self):  # review r2 N5b
        self.propose(f"{self.l1['name']}, {self.l2['name']} | hey")
        self.l1["jid"] = ""
        self.vote()
        self.assertEqual((self.to(J1), self.to(J2)), ([], ["hey"]))
        self.assertIn(f"NOT sent to: {self.l1['name']}", self.sent[-1][1])


if __name__ == "__main__":
    unittest.main()
