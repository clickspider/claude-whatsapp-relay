"""#242 (Tom, 21 Nov 2026): a lead agent sent "I wrote the lead file and sent this reply:" as part of its message.
split_report now cuts such work-report lines at the start or end (English words, in a message of any script); lines that speak to the reader stay."""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import relay  # noqa: E402
from test_batch_publish import Patch  # noqa: E402


class WorkReport(unittest.TestCase):
    def test_cut(self):
        for text, body, cut in (
                ("I wrote the lead file and sent this reply:\n\nthanks Tom, we will get in touch with you",
                 "thanks Tom, we will get in touch with you", ["I wrote the lead file and sent this reply:"]),
                ("Here is my reply:\nhey noa, what are you building?", "hey noa, what are you building?", ["Here is my reply:"]),
                ("hey there\n\nI saved the lead.json and stopped.", "hey there", ["I saved the lead.json and stopped."]),
                ("I updated the CSV and replied to him.", "", ["I updated the CSV and replied to him."]),
                ("שלום\n\nI wrote the lead file and sent this reply:", "שלום", ["I wrote the lead file and sent this reply:"]),
                ("Here's my reply, short and warm\nhey", "hey", ["Here's my reply, short and warm"]),  # r1 F2
                ("Done. Sent this reply:\nhey", "hey", ["Done. Sent this reply:"]),
                ("**I wrote the lead file and sent this reply:**\nhey", "hey", ["**I wrote the lead file and sent this reply:**"]),  # r1 F3
                ("Here's what I sent:\nhey", "hey", ["Here's what I sent:"]),
                ("I sent the photos in the chat\nhey", "hey", ["I sent the photos in the chat"])):
            self.assertEqual(relay.split_report(text), (body, cut), text)

    def test_kept(self):
        for text in ("Here's what I sent the venue: we confirm 41 guests on 12 July",  # r2 F5
                     "I sent you the reply yesterday", "I sent the reply " + "x" * 200,  # r1 F2: you-guard, 200 cap
                     "I sent you the deck yesterday, did you see it?", "thanks Tom, sent this to daniel already",
                     "sent! 🙂", "how far along is it?", "I wrote a CRM for vets, its live",
                     "hey, this is Daniel's assistant. daniel reads everything here\nwhat are you building?",
                     "hey Lara\nHere's the answer: yes, Saturday works.",  # r4 F1: reader lines stay
                     "Please send Oma this message:\nHi Oma, the dinner moves to 19:00.",
                     "Here's the answer from the school: no.\nI'll call them tomorrow."):
            self.assertEqual(relay.split_report(text), (text, []), text)

    def test_deliver_holds_an_all_report_answer_for_the_owner(self):
        notes, sent = [], []
        a = {"name": "hob-1", "trust": "reply", "images": False, "videos": False, "files": False, "checkins": False,
             "ask_contact": False, "mentions": False, "gifs": False, "trial_hours": 0, "home": "/tmp"}
        with Patch(CFG={"prompts": {"owner_note_marker": "NOTE"}, "owner": {"name": "Owner"}},
                   agent_note=lambda n, t, dry=False: notes.append(t), send_text=lambda *x, **k: sent.append(x),
                   sending_text=lambda *x: None, pick_react=lambda *x: None, log_thread=lambda *x, **k: None,
                   apply_fixes=lambda c, o: o, pick_quote=lambda *x: None):
            relay.deliver("31611111111@s.whatsapp.net", a, "I updated the CSV and replied to him.", False)
        self.assertEqual(sent, [])
        self.assertTrue(any("I updated the CSV" in n for n in notes))


class Media(unittest.TestCase):
    """#242 (Lara, 21 Nov 2026): 10 pictures under @@FILE were dropped without a word (files = false)."""
    A = {"name": "lara", "trust": "reply", "images": True, "videos": False, "files": False, "checkins": False,
         "ask_contact": False, "mentions": False, "gifs": False, "trial_hours": 0, "home": "/tmp"}

    def run_deliver(self, a, out, allow_hold=True):
        notes, sent, imgs = [], [], []
        with Patch(CFG={"prompts": {"owner_note_marker": "NOTE"}, "owner": {"name": "Owner"}, "ui": {"polls": False}},
                   OWNER="15551234567@s.whatsapp.net",
                   agent_note=lambda n, t, dry=False: notes.append(t), send_text=lambda c, t, **k: sent.append((c, t)),
                   sending_text=lambda *x: None, pick_react=lambda *x: None, log_thread=lambda *x, **k: None,
                   apply_fixes=lambda c, o: o, pick_quote=lambda *x: None, flag=lambda *x: None,
                   send_agent_image=lambda a, c, spec, **k: imgs.append((spec, k.get("exts")))):
            relay.deliver("31627565678@s.whatsapp.net", a, out, False, allow_hold=allow_hold)
        return notes, sent, imgs

    def test_picture_under_file_goes_as_a_picture(self):
        notes, sent, imgs = self.run_deliver(self.A, "here they are\n@@FILE: photobooth-frame/mockup-1.png\n@@IMAGE: b.jpg | two")
        self.assertEqual(sorted(s for s, _ in imgs), ["b.jpg | two", "photobooth-frame/mockup-1.png"])
        self.assertEqual(sent, [("31627565678@s.whatsapp.net", "here they are")])
        self.assertFalse(notes)

    def test_a_refused_file_sends_nothing_and_tells_all_also_on_an_inbox_turn(self):
        out = "here are the 3 pictures and the quote\n@@IMAGE: a.png\n@@FILE: c.png\n@@FILE: quote.pdf"
        for allow_hold in (True, False):
            notes, sent, imgs = self.run_deliver(self.A, out, allow_hold)
            self.assertEqual((imgs, sent), ([], []))  # no text, no pictures, no draft to ok
            n = next(n for n in notes if "NOTHING was sent to lara" in n)
            for part in ("quote.pdf", "files = false", "a.png", "c.png", "here are the 3 pictures"):
                self.assertIn(part, n)

    def test_r3_note_before_receipt_and_lost_reminders_named(self):
        order = []
        with Patch(CFG={"prompts": {"owner_note_marker": "NOTE"}, "owner": {"name": "Owner"}, "ui": {"polls": False}},
                   OWNER="15551234567@s.whatsapp.net",
                   agent_note=lambda n, t, dry=False: order.append(("note", t)),
                   sending_text=lambda refs, t: order.append(("receipt", t)),
                   send_text=lambda *x, **k: order.append(("send", x)), pick_react=lambda *x: order.append(("react",)),
                   log_thread=lambda *x, **k: None, apply_fixes=lambda c, o: o, flag=lambda *x: order.append(("flag", x)),
                   send_agent_image=lambda *x, **k: order.append(("img", x))):
            relay.deliver("c@s", self.A, "hi\n@@REACT: 👍\n@@REMIND: 2026-11-22 10:00 | call\n@@FILE: q.pdf", False,
                          refs=["m1"])
        self.assertEqual([k for k, *_ in order], ["note", "receipt"])
        self.assertIn("@@REMIND 2026-11-22 10:00 | call", order[0][1])

    def test_r4_F1_unsure_report_line_holds_a_draft_or_sends_nothing(self):
        out = "Sent the reply to the landlord, he agrees.\nLet us look."
        notes, sent, imgs = self.run_deliver(self.A, out)
        self.assertEqual([c for c, _ in sent], ["15551234567@s.whatsapp.net"])  # only the owner's draft
        self.assertIn("Let us look.", sent[0][1])
        self.assertIn("NOT in this draft: Sent the reply to the landlord", sent[0][1])
        notes, sent, imgs = self.run_deliver(self.A, out, allow_hold=False)  # inbox/intro: no draft path
        self.assertEqual(sent, [])
        self.assertTrue(any("NOTHING was sent to lara" in n and "Let us look." in n for n in notes))
        self.assertTrue(any("Send it yourself" in n for n in notes))  # r5 M14

    def test_r5_N1_N2_unsure_cut_with_files_sends_nothing(self):
        for out in ("I updated the csv with the new RSVPs, we are at 41.\n@@IMAGE: chart.png",
                    "Sent the reply to the landlord, he agrees.\nHere are the photos of the flat\n@@IMAGE: a.png\n@@IMAGE: b.png"):
            notes, sent, imgs = self.run_deliver(self.A, out)
            self.assertEqual((sent, imgs), ([], []), out)
            n = next(n for n in notes if "NOTHING was sent to lara" in n)
            self.assertIn("it has files", n)
            self.assertIn(".png", n)

    def test_r5_N3_report_line_leading_into_content_is_a_draft(self):
        for out in ("Sent the reply to the school, they answered:\nNo trips on Friday.",
                    "I wrote the reply to the venue like this:\nWe confirm 41 guests.",
                    "I sent my reply to the school, they answered:\nNo trips on Friday.",  # r6 R1
                    "Sent my answer to the bank, their reply:\nThe loan is approved."):
            notes, sent, imgs = self.run_deliver(self.A, out)
            self.assertEqual([c for c, _ in sent], ["15551234567@s.whatsapp.net"], out)  # owner draft only
            self.assertIn("NOT in this draft", sent[0][1])

    def test_r5_headers_still_cut_clean(self):
        for out, body in (("Here is my reply:\nשלום יעקב", "שלום יעקב"), ("Done. Sent this reply:\nhey", "hey"),
                          ("Here is the reply from the bank:\nhey", "hey"), ("Here's what I sent:\nhey", "hey")):  # r6 P3
            _, sent, _ = self.run_deliver(self.A, out)
            self.assertEqual(sent, [("31627565678@s.whatsapp.net", body)], out)

    def test_r4_F1_reader_line_and_tom_case_go_out(self):
        _, sent, _ = self.run_deliver(self.A, "hey Lara\nHere's the answer: yes, Saturday works.")
        self.assertEqual(sent, [("31627565678@s.whatsapp.net", "hey Lara\nHere's the answer: yes, Saturday works.")])
        _, sent, _ = self.run_deliver(self.A, "I wrote the lead file and sent this reply:\n\nthanks Tom")
        self.assertEqual(sent, [("31627565678@s.whatsapp.net", "thanks Tom")])

    def test_r4_F2_refused_turn_keeps_notes_and_checkin(self):
        notes, sent, _ = self.run_deliver(self.A, "hi\n@@NOTE: for daniel\n@@NEXT_CHECKIN: 2026-11-22 10:00\n@@FILE: q.pdf")
        self.assertEqual(sent, [])
        self.assertIn("for daniel", notes)
        self.assertTrue(any("@@NEXT_CHECKIN 2026-11-22 10:00" in n for n in notes))

    def test_r4_F2_upper_case_png_goes_as_a_picture(self):
        notes, sent, imgs = self.run_deliver(self.A, "here\n@@FILE: A.PNG")
        self.assertEqual(imgs, [("A.PNG", None)])
        self.assertFalse(notes)

    def test_r4_F2_agent_args_carry_the_media_prompt(self):
        import tempfile
        from test_config import write_cfg
        from test_voice import AGENT
        with tempfile.TemporaryDirectory() as tmp:
            cfg = relay.load_config(write_cfg(tmp, AGENT + "images = true\n"))
            self.assertIn("MEDIA:", " ".join(relay.agent_args(cfg, relay.agents(cfg)[0], "s", True)))

    def test_empty_body_with_a_refused_file_names_the_allowed_pictures_too(self):
        notes, sent, imgs = self.run_deliver(self.A, "@@IMAGE: a.png\n@@IMAGE: b.png\n@@FILE: q.pdf")
        self.assertEqual((imgs, sent), ([], []))
        self.assertTrue(any("a.png" in n and "b.png" in n and "q.pdf" in n for n in notes))

    def test_file_type_wins_when_both_flags_are_on(self):  # r2 F2: mom/dennis have images and files
        notes, sent, imgs = self.run_deliver(dict(self.A, files=True), "here\n@@FILE: x.png\n@@FILE: q.pdf")
        self.assertEqual(imgs, [("x.png", None), ("q.pdf", (".pdf",))])

    def test_media_prompt_names_only_allowed_markers(self):
        self.assertIn("@@IMAGE:", relay.media_prompt(self.A))
        self.assertNotIn("@@FILE:", relay.media_prompt(self.A))
        self.assertEqual(relay.media_prompt(dict(self.A, images=False)), "")

    def test_all_report_answer_says_nothing_was_sent(self):
        notes, sent, _ = self.run_deliver(self.A, "I updated the CSV and replied to him.")
        self.assertEqual(sent, [])
        self.assertTrue(any("NOTHING was sent to lara" in n for n in notes))


class History(unittest.TestCase):
    def test_r1_F4_own_report_message_shows_as_hidden_not_empty(self):
        import tempfile, sqlite3
        home = tempfile.mkdtemp()
        rows = [("2026-11-21 14:46:37", "me", 1, "I updated the CSV and replied to him.", ""),
                ("2026-11-21 14:46:26", "316", 0, "hey", "")]
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE messages (timestamp, sender, is_from_me, content, media_type, chat_jid)")
        db.executemany("INSERT INTO messages VALUES (?,?,?,?,?,'c@s')", rows)
        with Patch(CFG={"limits": {"history_messages": 10}}, db=lambda name: db, member=lambda a, s: s):
            path = relay.write_history({"jid": "c@s", "home": home, "members": {}})
        text = relay.read(path)
        self.assertIn("(our message, hidden as a report)", text)
        self.assertNotIn("(empty)", text)


if __name__ == "__main__":
    unittest.main()
