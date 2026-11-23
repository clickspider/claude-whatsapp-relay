"""#242 (Daniel 23 Nov 2026 11:46, "avoid clicks and friction"): a lead agent with booking = "<user>/<slug>" offers
free call times from cal.com in the chat; '@@BOOK: <start> | <email> | <name>' is checked against a fresh list and
booked by the relay, once per chat. The agent never sees the calendar and has no tool."""
import datetime, io, os, sys, tempfile, unittest, urllib.error
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import relay  # noqa: E402
from test_batch_publish import Patch  # noqa: E402
from test_config import write_cfg  # noqa: E402
from test_leads import HOB  # noqa: E402

LEAD_JID = "31612345678@s.whatsapp.net"
AMS = ZoneInfo("Europe/Amsterdam")
CONF = HOB.replace('name = "hob"\n', 'name = "hob"\nbooking = "dan-x/quickchat"\ntimezone = "Europe/Amsterdam"\n', 1)


def at(day, hh, mm=0):
    d = datetime.datetime.now(AMS).date() + datetime.timedelta(days=day)
    return datetime.datetime(d.year, d.month, d.day, hh, mm, tzinfo=AMS)


class Booking(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        for n in ("hob", "bob"):
            os.makedirs(os.path.join(self.tmp.name, "agents", n))
            with open(os.path.join(self.tmp.name, "agents", n, "RULES.md"), "w") as f:
                f.write(f"{n} rules")
        self.cfg = relay.load_config(write_cfg(self.tmp.name, CONF))
        self.cfg["paths"]["state_dir"] = self.tmp.name
        self.assertEqual(relay.validate(self.cfg)[0], [])
        self.hob = next(a for a in self.cfg["agents"] if a["name"] == "hob")
        self.lead = relay.lead_agent(self.hob, LEAD_JID, "31612345678")
        self.cfg["agents"].append(self.lead)
        relay._slots.clear()
        self.free = [at(2, 9, 30), at(2, 10), at(2, 13, 30), at(2, 16, 30), at(2, 16, 45), at(3, 11), at(4, 14),
                     at(5, 10)]
        self.posts, self.sent, self.notes, self.fail = [], [], [], None

    def tearDown(self):
        self.tmp.cleanup()

    def cal(self, path, params=None, body=None, version=""):
        if path == "slots":
            out = {}
            for s in self.free:
                out.setdefault(f"{s:%Y-%m-%d}", []).append({"start": s.isoformat()})
            return {"data": out, "status": "success"}
        self.posts.append((body, version))
        if self.fail:
            raise self.fail
        return {"data": {"meetingUrl": "https://meet.google.com/abc-defg-hij"}}

    def run_book(self, line, dry=False):
        with Patch(CFG=self.cfg, OWNER="own@s", cal_api=self.cal,
                   send_text=lambda c, t, **k: self.sent.append((c, t)),
                   agent_note=lambda n, t, dry=False: self.notes.append(t)):
            relay.book_call(LEAD_JID, self.lead, line, dry)

    def prompt(self):
        with Patch(CFG=self.cfg, cal_api=self.cal):
            return relay.booking_prompt(self.lead)

    def to_lead(self):
        return [t for c, t in self.sent if c == LEAD_JID]

    def test_config_gate(self):
        bad = relay.load_config(write_cfg(self.tmp.name, CONF.replace("dan-x/quickchat", "dan x/../q")))
        self.assertTrue(any("booking must be" in e for e in relay.validate(bad)[0]))
        f, _, err = relay.parse_keys(["booking=dan-x/quickchat"])
        self.assertEqual((f, err, relay.check_values(f)), ({"booking": "dan-x/quickchat"}, [], []))
        self.assertTrue(relay.check_values({"booking": "https://evil/x"}))
        with Patch(CFG=self.cfg):
            with open(self.cfg["config_path"]) as h:
                text = h.read()
            self.assertIn("booking works only on a lead agent",
                          " ".join(relay.config_now("bob", {"booking": "dan-x/quickchat"}, self.cfg, text)[0]))

    def test_prompt_has_only_work_hour_times_and_no_calendar(self):
        p = self.prompt()
        self.assertNotIn(at(2, 9, 30).isoformat(), p)  # before 10:00
        self.assertNotIn(at(2, 16, 45).isoformat(), p)  # ends after 17:00
        for s in (at(2, 10), at(2, 13, 30), at(3, 11), at(4, 14)):
            self.assertIn(s.isoformat(), p)
        self.assertNotIn(at(5, 10).isoformat(), p)  # first 3 days only
        self.assertIn("email", p)
        relay.flag(self.lead, "booked", "tue 24 nov 10:00 amsterdam time")
        self.assertIn("already booked", self.prompt())
        relay.flag(self.lead, "booked", "")
        self.free = []
        relay._slots.clear()
        self.assertIn("@@BOOK: link", self.prompt())

    def test_books_once_and_confirms_with_meet(self):
        self.run_book(f"{at(2, 10).isoformat()} | anna@example.com | Anna Builder")
        body, version = self.posts[0]
        self.assertEqual(version, "2024-08-13")
        self.assertEqual(body["start"], at(2, 10).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"))
        self.assertEqual((body["username"], body["eventTypeSlug"]), ("dan-x", "quickchat"))
        self.assertEqual(body["attendee"], {"name": "Anna Builder", "email": "anna@example.com",
                                            "timeZone": "Europe/Amsterdam", "language": "en"})
        self.assertIn("meet: https://meet.google.com/abc-defg-hij", self.to_lead()[0])
        self.assertIn("Call booked +31612345678 Anna Builder", self.notes[-1])
        self.run_book(f"{at(3, 11).isoformat()} | anna@example.com | Anna")  # a second one: never
        self.assertEqual(len(self.posts), 1)
        self.assertIn("already booked", self.notes[-1])

    def test_a_time_not_free_or_outside_hours_is_never_booked(self):
        for start in (at(2, 9, 30), at(2, 11), at(2, 16, 45), "tomorrow 10", at(2, 10).replace(tzinfo=None)):
            self.run_book(f"{start.isoformat() if hasattr(start, 'isoformat') else start} | a@b.co | A")
        self.assertEqual(self.posts, [])
        self.assertTrue(all(t.startswith("that time is not free anymore") for t in self.to_lead()))

    def test_no_email_asks_for_it(self):
        self.run_book(f"{at(2, 10).isoformat()} | not an email | A")
        self.assertEqual(self.posts, [])
        self.assertIn("send your email", self.to_lead()[0])

    def test_refused_booking_sends_the_link_once(self):
        self.fail = urllib.error.HTTPError("u", 400, "bad", {}, io.BytesIO(b"slot taken"))
        self.run_book(f"{at(2, 10).isoformat()} | a@b.co | A")
        self.assertEqual(self.to_lead(), ["easiest is to grab a slot here: https://cal.com/dan-x/quickchat"])
        self.assertIsNone(relay.flag(self.lead, "booked"))  # nothing booked: a later pick may try again
        self.run_book(f"{at(3, 11).isoformat()} | a@b.co | A")
        self.assertEqual(len(self.to_lead()), 1)  # the link never twice
        self.assertIn("the link was sent before", self.notes[-1])

    def test_unknown_result_never_books_again(self):
        self.fail = TimeoutError("timed out")
        self.run_book(f"{at(2, 10).isoformat()} | a@b.co | A")
        self.assertIn("unknown", relay.flag(self.lead, "booked"))
        self.assertIn("Check the calendar", self.notes[-1])
        self.run_book(f"{at(3, 11).isoformat()} | a@b.co | A")
        self.assertEqual(len(self.posts), 1)

    def test_daily_cap_and_dry_run(self):
        self.run_book(f"{at(2, 10).isoformat()} | a@b.co | A", dry=True)
        self.assertEqual(self.posts, [])
        self.assertIn("(would book", self.sent[-1][1])
        relay.flag(self.hob, "bookings-day", f"{relay.agent_now(self.hob):%Y-%m-%d} {relay.BOOK_PER_DAY}")
        self.run_book(f"{at(2, 10).isoformat()} | a@b.co | A")
        self.assertEqual(self.posts, [])
        self.assertIn("bookings a day are used", self.notes[-1])

    def test_book_line_never_reaches_the_chat_and_needs_booking(self):
        out, books = relay.take_contacts("@@BOOK: 2026-11-24T10:00:00+01:00 | a@b.co | A", relay.BOOK_RE)
        self.assertEqual((out, books), ("", ["2026-11-24T10:00:00+01:00 | a@b.co | A"]))
        bob = next(a for a in self.cfg["agents"] if a["name"] == "bob")
        with Patch(CFG=self.cfg, cal_api=self.cal, agent_note=lambda n, t, dry=False: self.notes.append(t)):
            relay.book_call(bob["jid"], bob, "link")
            self.assertEqual(relay.booking_prompt(bob), "")
        self.assertIn("no booking", self.notes[-1])


if __name__ == "__main__":
    unittest.main()
