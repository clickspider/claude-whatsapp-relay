"""#242 (Tom, 21 Nov 2026): a lead agent sent "I wrote the lead file and sent this reply:" as part of its message.
split_report now cuts such work-report lines at the start or end, in any script; lines that speak to the reader stay."""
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
                ("שלום\n\nI wrote the lead file and sent this reply:", "שלום", ["I wrote the lead file and sent this reply:"])):
            self.assertEqual(relay.split_report(text), (body, cut), text)

    def test_kept(self):
        for text in ("I sent you the deck yesterday, did you see it?", "thanks Tom, sent this to daniel already",
                     "sent! 🙂", "how far along is it?", "I wrote a CRM for vets, its live",
                     "hey, this is Daniel's assistant. daniel reads everything here\nwhat are you building?"):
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


if __name__ == "__main__":
    unittest.main()
