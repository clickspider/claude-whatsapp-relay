"""#285 (Daniel 30 Nov 2026 22:31): one vote for a batch of similar mails. show-batch / send-batch keep every
gate of the one-mail path: the relay's own poll, only "Send all" opens it, exactly the shown ids and versions,
one vote = one batch. Against a fake Gmail: no real mail is ever sent here. Run: python3 -m unittest discover tests"""
import base64, io, json, os, sys, tempfile, time, unittest
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import relay  # noqa: E402
import test_gmail_send  # noqa: E402
import gmail_send as gs  # noqa: E402

IDS = ["r1111111", "r2222222", "r3333333"]
TEMPLATE = "hi {name},\n\ni run a small builders circle in Amsterdam.\nwould you host us?\n\nDaniel Frey\nhttps://houseofbuilders.nl"


def raw(to, body):
    m = f"To: {to}\r\nSubject: House of Builders x {to.split('@')[1]}\r\n\r\n{body}\r\n"
    return base64.urlsafe_b64encode(m.encode()).decode()


class Batch(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.conf = os.path.join(self.tmp, "relay.config.toml")
        with open(self.conf, "w") as f:
            f.write('[paths]\nstate_dir = "."\n[mail]\nuser = "me@gmail.com"\n')
        self.bodies = {d: TEMPLATE.format(name=n) for d, n in zip(IDS, ("Anna", "Bob", "Cleo"))}
        self.to = dict(zip(IDS, ("a@one.io", "b@two.io", "c@three.io")))
        self.sent, self.failing = [], set()

        def api(tok, path, body=None):
            if body is not None:
                self.assertEqual(path, "drafts/send")
                if body["id"] in self.failing:
                    raise TimeoutError("timed out")
                self.sent.append(body["id"])
                return {"id": "m" + body["id"]}
            did = path.split("/")[1].split("?")[0]
            return {"message": {"raw": raw(self.to[did], self.bodies[did])}}
        for p in (mock.patch.object(gs, "access", return_value="tok"), mock.patch.object(gs, "api", api),
                  mock.patch.object(gs, "thread_old", return_value=None)):
            p.start()
            self.addCleanup(p.stop)

    def run_cmd(self, cmd, ids=IDS):
        with redirect_stdout(io.StringIO()) as out:
            try:
                with mock.patch.object(gs, "CONF", self.conf):
                    gs.main([cmd, *ids])
            except SystemExit as e:
                return out.getvalue() + str(e)
        return out.getvalue()

    def slot(self):
        return gs.load(os.path.join(self.tmp, "mail-send", "pending.json"), {})

    def test_each_mail_of_a_batch_gets_its_last_sent_line(self):  # #297
        os.makedirs(os.path.join(self.tmp, "mail-send"), exist_ok=True)
        with open(os.path.join(self.tmp, "mail-send", "sent.log"), "w") as f:
            f.write(json.dumps({"time": "2026-11-30 22:40:01", "to": "b@two.io", "subject": "hello two", "message": "m9"}) + "\n")
        out = self.run_cmd("show-batch")
        self.assertIn("Last sent to a@one.io: nothing from this gate yet", out)
        self.assertIn("Last sent to b@two.io: 2026-11-30 22:40, subject 'hello two' (1 sent to this address so far)", out)
        self.assertIn("Last sent to b@two.io", self.slot()["summary"])

    def asked_and_voted(self, choice, poll="P1"):
        gs.save(os.path.join(self.tmp, "mail-send", "pending.json"),
                dict(self.slot(), status="asked", poll=poll, asked=time.time(),
                     vote={"poll": poll, "choice": choice, "time": time.time()}))

    def test_show_lists_every_mail_and_hides_no_difference(self):
        out = self.run_cmd("show-batch")
        self.assertIn("3 mails to send, one vote for all", out)
        self.assertIn("hi Anna,", out)  # mail 1 whole
        self.assertEqual(out.count("i run a small builders circle"), 1)  # the shared text once
        for to, name in (("b@two.io", "Bob"), ("c@three.io", "Cleo")):
            self.assertIn(f"To: {to}", out)
            self.assertIn(f"+ 1: hi {name},", out)  # every line that differs is listed, with its place
        p = self.slot()
        self.assertEqual((p["kind"], p["status"], [d["draft"] for d in p["drafts"]]), ("batch", "requested", IDS))
        self.assertEqual(p["summary"], out[:len(p["summary"])])
        self.assertEqual(self.sent, [])

    def test_an_added_line_in_one_mail_is_shown(self):
        self.bodies[IDS[2]] += "\nPS: wire the deposit to NL00BANK123"
        out = self.run_cmd("show-batch")
        self.assertIn("+ 8: PS: wire the deposit to NL00BANK123", out)

    def test_send_all_sends_exactly_the_batch_once(self):
        self.run_cmd("show-batch")
        self.assertIn("not asked yet", self.run_cmd("send-batch"))
        self.asked_and_voted(gs.SEND_ALL)
        out = self.run_cmd("send-batch")
        self.assertEqual(out.count("SENT: draft"), 3)
        self.assertEqual(self.sent, IDS)
        self.assertIn("one vote = one action", self.run_cmd("send-batch"))
        self.assertEqual(self.sent, IDS)
        with open(os.path.join(self.tmp, "mail-send", "sent.log")) as f:
            lines = [json.loads(l) for l in f]
        self.assertEqual([(l["draft"], l["poll"]) for l in lines], [(d, "P1") for d in IDS])

    def test_only_send_all_opens_it(self):
        self.run_cmd("show-batch")
        for choice, why in ((gs.SEND, "voted not to"), (gs.NO, "voted not to"), (gs.PICK, "picked some")):
            self.asked_and_voted(choice)
            self.assertIn(why, self.run_cmd("send-batch"))
        self.assertEqual(self.sent, [])

    def test_other_ids_or_order_or_a_single_send_never_use_the_vote(self):
        self.run_cmd("show-batch")
        self.asked_and_voted(gs.SEND_ALL)
        for ids in (IDS[:2], IDS[::-1], IDS + ["r4444444"]):
            self.to.setdefault("r4444444", "d@four.io")
            self.bodies.setdefault("r4444444", "x")
            self.assertIn("NOT SENT", self.run_cmd("send-batch", ids))
        self.assertIn("not shown to the owner first", self.run_cmd("send", IDS[:1]))
        self.assertEqual(self.sent, [])

    def test_one_changed_draft_stops_the_whole_batch(self):
        self.run_cmd("show-batch")
        self.asked_and_voted(gs.SEND_ALL)
        self.bodies[IDS[1]] += "\nnew line"
        out = self.run_cmd("send-batch")
        self.assertIn(f"draft {IDS[1]} changed", out)
        self.assertEqual(self.sent, [])

    def test_a_one_mail_vote_never_opens_a_batch(self):
        gs.save(os.path.join(self.tmp, "mail-send", "pending.json"),
                {"kind": "send", "draft": IDS[0], "hash": "h", "time": time.time(), "poll": "P1",
                 "vote": {"poll": "P1", "choice": gs.SEND, "time": time.time()}})
        self.assertIn("not shown to the owner together", self.run_cmd("send-batch"))
        self.assertEqual(self.sent, [])

    def test_a_failed_send_is_unknown_and_the_rest_still_go(self):
        self.run_cmd("show-batch")
        self.asked_and_voted(gs.SEND_ALL)
        self.failing = {IDS[1]}
        out = self.run_cmd("send-batch")
        self.assertIn(f"OUTCOME UNKNOWN: the send of draft {IDS[1]}", out)
        self.assertIn("NOT ALL SENT: 2 of 3", out)
        self.assertLess(out.index(f"SENT: draft {IDS[0]}"), out.index("OUTCOME UNKNOWN"))
        self.assertEqual(self.sent, [IDS[0], IDS[2]])
        self.failing = set()
        self.assertIn("one vote = one action", self.run_cmd("send-batch"))  # never again on the same vote

    def test_a_draft_changed_during_the_batch_is_not_sent(self):  # review #285 F4
        self.run_cmd("show-batch")
        self.asked_and_voted(gs.SEND_ALL)
        real = gs.api
        def api(tok, path, body=None):
            if body is not None and body["id"] == IDS[1]:
                self.bodies[IDS[2]] += "\nedited meanwhile"
            return real(tok, path, body)
        with mock.patch.object(gs, "api", api):
            out = self.run_cmd("send-batch")
        self.assertIn(f"NOT SENT: draft {IDS[2]} changed", out)
        self.assertEqual(self.sent, IDS[:2])

    def test_files_are_named_after_their_mail(self):  # review #285 F2
        from email.message import EmailMessage
        msgs = []
        for i, to in enumerate(("a@one.io", "b@two.io")):
            m = EmailMessage()
            m["To"], m["Subject"] = to, "x"
            m.set_content("hi")
            m.add_attachment(bytes([i]), maintype="application", subtype="pdf", filename="CV.pdf")
            msgs.append(gs.email.message_from_bytes(m.as_bytes(), policy=gs.email.policy.default))
        with mock.patch.object(gs, "draft", side_effect=[(f"h{i}", m, "") for i, m in enumerate(msgs)]):
            self.run_cmd("show-batch", IDS[:2])
        self.assertEqual([os.path.basename(f) for f in self.slot()["files"]], ["1-CV.pdf", "2-CV.pdf"])

    def test_a_moved_line_gives_another_summary(self):  # review #285 R2-2 (F1)
        base = TEMPLATE.format(name="Anna")
        self.bodies[IDS[1]] = base.replace("would you", "Not this one:\nwould you")
        self.bodies[IDS[2]] = base.replace("i run", "Not this one:\ni run")
        out = self.run_cmd("show-batch")
        self.assertIn("+ 4: Not this one:", out)
        self.assertIn("+ 3: Not this one:", out)

    def test_a_kill_halfway_leaves_the_sent_lines(self):  # review #285 R2-2 (F3)
        self.run_cmd("show-batch")
        self.asked_and_voted(gs.SEND_ALL)
        real = gs.api
        def api(tok, path, body=None):
            if body is not None and body["id"] == IDS[2]:
                raise KeyboardInterrupt
            return real(tok, path, body)
        out = io.StringIO()
        with mock.patch.object(gs, "api", api), mock.patch.object(gs, "CONF", self.conf), redirect_stdout(out):
            with self.assertRaises(KeyboardInterrupt):
                gs.main(["send-batch", *IDS])
        self.assertEqual(out.getvalue().count("SENT: draft"), 2)

    def test_a_draft_that_cannot_be_read_again_is_skipped(self):  # review #285 R2-1
        self.run_cmd("show-batch")
        self.asked_and_voted(gs.SEND_ALL)
        real = gs.api
        def api(tok, path, body=None):
            if body is None and IDS[1] in path and self.sent:
                raise TimeoutError("503")
            return real(tok, path, body)
        with mock.patch.object(gs, "api", api):
            out = self.run_cmd("send-batch")
        self.assertIn(f"NOT SENT: draft {IDS[1]} could not be read again", out)
        self.assertIn("NOT ALL SENT: 2 of 3", out)
        self.assertEqual(self.sent, [IDS[0], IDS[2]])

    def test_bad_ids_are_refused(self):
        for ids in (IDS[:1], IDS + IDS[:1], [f"r{i}0000000" for i in range(11)], IDS[:2] + ["/etc/x.toml"]):
            self.assertIn("2 to 10 different draft ids", self.run_cmd("show-batch", ids))
        self.assertEqual(self.slot(), {})

    def test_a_redirect_link_in_one_draft_stops_the_show(self):
        self.bodies[IDS[2]] = "see https://www.google.com/url?q=https://x.nl&source=gmail&sa=E"
        out = self.run_cmd("show-batch")
        self.assertIn(f"gmail_draft.py unwrap {IDS[2]}", out)
        self.assertEqual(self.slot(), {})


class RelayBatch(unittest.TestCase):
    """The relay asks one Send all / Pick some / Don't send poll; Pick some sends nothing."""
    setUp = test_gmail_send.RelaySide.setUp

    def show(self, **entry):
        gs.request(self.path, dict({"kind": "batch", "drafts": [{"draft": d, "hash": "h"} for d in IDS],
                                    "subject": "3 mails", "files": [], "summary": "3 mails to send"}, **entry))

    def test_one_poll_with_three_options(self):
        self.show()
        relay.mail_gate_ask()
        self.assertEqual(self.polls_sent[0]["options"], [relay.MAIL_SEND_ALL, relay.MAIL_PICK, relay.MAIL_NO])
        self.assertEqual([relay.MAIL_SEND_ALL, relay.MAIL_PICK], [gs.SEND_ALL, gs.PICK])
        self.assertEqual(self.polls_sent[0]["question"], "Send these 3 mails?")
        self.assertEqual(self.texts, ["3 mails to send"])

    def test_send_all_is_recorded_and_a_change_takes_it_back(self):
        self.show()
        relay.mail_gate_ask()
        relay.on_vote("v1", relay.OWNER, relay.OWNER, "P1", relay.MAIL_SEND_ALL)
        self.assertEqual(gs.vote_ok(gs.load(self.path, {})), "")
        relay.on_vote("v2", relay.OWNER, relay.OWNER, "P1", relay.MAIL_SEND_ALL)  # same tap again: nothing
        self.assertNotIn("Changed: not sent.", self.texts)
        relay.on_vote("v3", relay.OWNER, relay.OWNER, "P1", relay.MAIL_PICK)
        self.assertIn("Write the numbers", self.texts[-1])  # review #285 F5
        self.assertIn(": Pick some", self.added[-1][1])
        self.assertNotEqual(gs.vote_ok(gs.load(self.path, {})), "")

    def test_pick_some_sends_nothing_and_asks_the_numbers(self):
        self.show()
        relay.mail_gate_ask()
        relay.on_vote("v1", relay.OWNER, relay.OWNER, "P1", relay.MAIL_PICK)
        self.assertIn("picked some", gs.vote_ok(gs.load(self.path, {})))
        self.assertIn("Write the numbers", self.texts[-1])
        self.assertIn(": Pick some", self.added[0][1])
        relay.on_vote("v2", relay.OWNER, relay.OWNER, "P1", relay.MAIL_SEND_ALL)  # a later Send all never reopens
        self.assertIn("picked some", gs.vote_ok(gs.load(self.path, {})))
        self.assertIn("vote is closed", self.texts[-1])

    def test_a_late_change_says_how_many_went(self):  # review #285 F6
        self.show()
        relay.mail_gate_ask()
        relay.on_vote("v1", relay.OWNER, relay.OWNER, "P1", relay.MAIL_SEND_ALL)
        with open(relay.st("mail-send/sent.log"), "w") as f:
            f.write(json.dumps({"poll": "P1", "message": "m1"}) + "\n" + json.dumps({"poll": "P1", "outcome": "UNKNOWN"}) + "\n")
        self.show()
        relay.mail_gate_ask()  # P2 replaced it
        relay.on_vote("v2", relay.OWNER, relay.OWNER, "P1", relay.MAIL_NO)
        self.assertIn("its mails were already partly sent", self.texts[-1])
        with open(relay.st("mail-send/sent.log"), "a") as f:
            f.write(json.dumps({"poll": "P1", "message": "m2"}) + "\n" + json.dumps({"poll": "P1", "message": "m3"}) + "\n")
        self.assertEqual(relay.mail_gate_done("P1"), "all sent")

    def test_the_coordinator_is_told_to_batch(self):
        for want in ("gmail_send.py show-batch", "send-batch <the same ids, same order>", "Pick some"):
            self.assertIn(want, relay.MAIL_RULES)


if __name__ == "__main__":
    unittest.main()
