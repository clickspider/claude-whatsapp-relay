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
        self.posts, self.sent, self.notes, self.err = [], [], [], None

    def tearDown(self):
        self.tmp.cleanup()

    def cal(self, path, params=None, body=None, version=""):
        if path == "slots":
            out = {}
            for s in self.free:
                out.setdefault(f"{s:%Y-%m-%d}", []).append({"start": s.isoformat()})
            return {"data": out, "status": "success"}
        self.posts.append((body, version))
        self.flag_at_post = relay.flag(self.lead, "booked")
        if self.err:
            raise self.err
        return {"status": "success", "data": {"uid": "u1", "meetingUrl": "https://meet.google.com/abc-defg-hij"}}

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
        self.assertEqual(version, relay.CAL_BOOK_VERSION)
        self.assertEqual(body["start"], at(2, 10).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"))
        self.assertEqual((body["username"], body["eventTypeSlug"]), ("dan-x", "quickchat"))
        self.assertEqual(body["attendee"], {"name": "Anna Builder", "email": "anna@example.com",
                                            "timeZone": "Europe/Amsterdam", "language": "en"})
        self.assertIn("meet: https://meet.google.com/abc-defg-hij", self.to_lead()[0])
        self.assertIn("Call booked +31612345678 Anna Builder", self.notes[-1])
        self.assertTrue(self.flag_at_post.endswith("(pending)"))  # on disk BEFORE the POST: at most once
        self.assertEqual(relay.flag(self.hob, "bookings-day"), f"{relay.agent_now(self.hob):%Y-%m-%d} 1")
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
        self.err = urllib.error.HTTPError("u", 400, "bad", {}, io.BytesIO(b"slot taken"))
        self.run_book(f"{at(2, 10).isoformat()} | a@b.co | A")
        self.assertEqual(self.to_lead(), ["easiest is to grab a slot here: https://cal.com/dan-x/quickchat"])
        self.assertIsNone(relay.flag(self.lead, "booked"))  # nothing booked: a later pick may try again
        self.run_book(f"{at(3, 11).isoformat()} | a@b.co | A")
        self.assertEqual(len(self.to_lead()), 1)  # the link never twice
        self.assertIn("the link was sent before", self.notes[-1])

    def test_unknown_result_never_books_again(self):
        self.err = TimeoutError("timed out")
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

    def test_a_5xx_or_408_is_unknown_never_refused(self):
        for code in (502, 408):
            relay.flag(self.lead, "booked", "")
            self.err = urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(b""))
            self.addCleanup(self.err.close)
            self.run_book(f"{at(2, 10).isoformat()} | a@b.co | A")
            self.assertIn("unknown", relay.flag(self.lead, "booked"))
            self.assertIn("will confirm the time", self.to_lead()[-1])
        self.assertNotIn("cal.com/", " ".join(self.to_lead()))

    def test_a_cut_off_reply_is_unknown_and_slots_errors_never_raise(self):
        import http.client
        self.err = http.client.IncompleteRead(b"")
        self.run_book(f"{at(2, 10).isoformat()} | a@b.co | A")
        self.assertIn("unknown", relay.flag(self.lead, "booked"))
        self.assertIn("not confirmed yet", self.prompt())
        relay._slots.clear()
        with Patch(CFG=self.cfg, cal_api=lambda *x, **k: (_ for _ in ()).throw(http.client.IncompleteRead(b""))):
            self.assertIsNone(relay.free_slots(self.hob))

    def test_two_hours_ahead_and_fresh_skips_the_cache(self):
        self.free = [datetime.datetime.now(AMS) + datetime.timedelta(minutes=30)] + self.free
        with Patch(CFG=self.cfg, cal_api=self.cal):
            first = relay.free_slots(self.hob)
            self.assertNotIn(self.free[0], first)
            self.free = [at(2, 10)]
            self.assertEqual(relay.free_slots(self.hob), first)  # cached
            self.assertEqual(relay.free_slots(self.hob, fresh=True), [at(2, 10)])

    def test_draft_template_or_held_answer_never_books(self):
        self.hob["trust"] = "draft"
        self.run_book(f"{at(2, 10).isoformat()} | a@b.co | A")
        self.assertEqual(self.posts, [])
        self.assertIn("trust = reply", self.notes[-1])
        bad = relay.load_config(write_cfg(self.tmp.name, CONF.replace('trust = "reply"', 'trust = "draft"', 1)))
        self.assertTrue(any("booking needs trust" in e for e in relay.validate(bad)[0]))
        with Patch(CFG=self.cfg, agent_note=lambda n, t, dry=False: self.notes.append(t)):
            out, books = relay.book_take(self.lead, "ok\n@@BOOK: x | a@b.co", True)
        self.assertEqual((out, books), ("ok", []))
        self.assertIn("held for the owner", self.notes[-1])

    def test_a_marker_not_at_line_start_is_dropped(self):
        with Patch(CFG=self.cfg, agent_note=lambda n, t, dry=False: self.notes.append(t)):
            out, books = relay.book_take(self.lead, "great\n\u200f@@BOOK: x | a@b.co\nsure `@@BOOK: y`", False)
        self.assertEqual((out, books), ("great", []))  # an RLM before it: not at the start either
        self.assertIn("not at the start", self.notes[-1])

    def test_gate_refuses_booking_on_a_contact(self):
        f, _, _ = relay.parse_contact("carl | 972501112233 | booking=dan-x/quickchat")
        self.assertIn("booking work only on a lead agent", " ".join(relay.check_contact(f, self.cfg)))
        bad = relay.load_config(write_cfg(self.tmp.name, CONF + '[[agent]]\nname = "carl"\njid = "972501112233@s.whatsapp.net"\nbooking = "a/b"\n'))
        self.assertTrue(any("booking works only on a lead agent" in e for e in relay.validate(bad)[0]))

    def test_contact_turn_wires_prompt_take_and_book(self):
        seen, booked, delivered = [], [], []
        with Patch(CFG=self.cfg, OWNER="own@s", cal_api=self.cal, log_thread=lambda *x, **k: None,
                   run_agent=lambda a, p: seen.append(p) or f"@@BOOK: {at(2, 10).isoformat()} | a@b.co | A\n@@BOOK: second",
                   deliver=lambda j, a, out, dry, **k: delivered.append(out), mark_sending=lambda *x: None,
                   book_call=lambda j, a, line, dry=False: booked.append((line, relay.flag(a, "book-request"))),
                   lead_sync=lambda a: None, resume_note=lambda m: "", media_text=lambda a, c, m, t, mt: t):
            relay.contact_turn(LEAD_JID, self.lead, "m1", "tuesday 10 works, a@b.co", None)
        self.assertIn("CALL BOOKING", seen[0])
        self.assertEqual(delivered, [""])  # the marker never reaches deliver (the chat)
        self.assertEqual(booked, [(f"{at(2, 10).isoformat()} | a@b.co | A", f"{at(2, 10).isoformat()} | a@b.co | A")])
        self.assertIsNone(relay.flag(self.lead, "book-request"))  # cleared after the booking ran

    def test_restart_finishes_or_flags_a_cut_off_booking(self):
        line = f"{at(2, 10).isoformat()} | a@b.co | A"
        relay.flag(self.lead, "book-request", line)  # crash before the POST: no 'booked'
        ran = []
        with Patch(CFG=self.cfg, cal_api=self.cal, enqueue=lambda k, fn: ran.append(k) or fn(),
                   agent_note=lambda n, t, dry=False: self.notes.append(t)):
            relay.book_recover(self.lead)
        self.assertEqual((ran, self.posts), ([self.lead["name"]], []))  # gate F-1: never booked blind; N-2: queued
        self.assertIn("NOT made", self.notes[-1])
        self.assertIsNone(relay.flag(self.lead, "book-request"))
        relay.flag(self.lead, "book-request", line)
        relay.flag(self.lead, "booked", "tue 24 nov 10:00 amsterdam time (pending)")  # crash after it
        with Patch(CFG=self.cfg, OWNER="own@s", send_text=lambda c, t, **k: self.sent.append((c, t)),
                   agent_note=lambda n, t, dry=False: self.notes.append(t)):
            relay.book_recover(self.lead)
        self.assertIn("unknown", relay.flag(self.lead, "booked"))
        self.assertIn("will confirm", self.to_lead()[-1])
        self.assertIn("Check the calendar", self.notes[-1])
        self.assertIsNone(relay.flag(self.lead, "book-request"))


    def test_r2_request_on_disk_before_the_agent_text_goes_out(self):
        on_disk = []
        with Patch(CFG=self.cfg, OWNER="own@s", cal_api=self.cal, log_thread=lambda *x, **k: None,
                   run_agent=lambda a, p: f"sure, booking it\n@@BOOK: {at(2, 10).isoformat()} | a@b.co | A",
                   deliver=lambda j, a, out, dry, **k: on_disk.append((out, relay.flag(a, "book-request"))),
                   mark_sending=lambda *x: None, book_call=lambda *x, **k: None, lead_sync=lambda a: None,
                   resume_note=lambda m: "", media_text=lambda a, c, m, t, mt: t):
            relay.contact_turn(LEAD_JID, self.lead, "m1", "tue 10", None)
        self.assertEqual(on_disk, [("sure, booking it", f"{at(2, 10).isoformat()} | a@b.co | A")])

    def test_r2_held_by_hold_marker_books_nothing(self):
        booked = []
        with Patch(CFG=self.cfg, OWNER="own@s", cal_api=self.cal, log_thread=lambda *x, **k: None,
                   run_agent=lambda a, p: f"@@HOLD\n@@BOOK: {at(2, 10).isoformat()} | a@b.co | A",
                   deliver=lambda *x, **k: None, mark_sending=lambda *x: None, lead_sync=lambda a: None,
                   book_call=lambda *x, **k: booked.append(x), resume_note=lambda m: "",
                   agent_note=lambda n, t, dry=False: self.notes.append(t), media_text=lambda a, c, m, t, mt: t):
            relay.contact_turn(LEAD_JID, self.lead, "m1", "tue 10", None)
        self.assertEqual(booked, [])
        self.assertIn("held for the owner", self.notes[-1])

    def test_r2_recovery_waits_for_a_working_bridge_and_reports_a_lost_confirmation(self):
        relay.flag(self.lead, "book-request", "x | a@b.co")
        relay.flag(self.lead, "booked", "tue 24 nov 10:00 amsterdam time (pending)")
        def down(*x, **k):
            raise OSError("bridge down")
        with Patch(CFG=self.cfg, OWNER="own@s", send_text=down, agent_note=lambda n, t, dry=False: None):
            relay.book_recover_all()  # never raises
        self.assertTrue(relay.flag(self.lead, "booked").endswith("(pending)"))  # nobody told yet: still pending
        self.assertEqual(relay.flag(self.lead, "book-request"), "x | a@b.co")
        with Patch(CFG=self.cfg, OWNER="own@s", send_text=lambda c, t, **k: self.sent.append((c, t)),
                   agent_note=lambda n, t, dry=False: self.notes.append(t)):
            relay.book_recover_all()
            self.assertIn("will confirm", self.to_lead()[-1])
            relay.flag(self.lead, "book-request", "x | a@b.co")  # booked for real, crash at the confirmation
            relay.flag(self.lead, "booked", "tue 24 nov 10:00 amsterdam time")
            relay.book_recover_all()
        self.assertIn("confirmation to them may not have gone out", self.notes[-1])
        self.assertIsNone(relay.flag(self.lead, "book-request"))

    def test_r2_gates_refuse_booking_on_a_draft_lead(self):
        f, _, _ = relay.parse_contact(f"newlead | lead | lead_prefix={relay.lead_words(self.hob['lead_prefix'])} | "
                                      "trust=draft | booking=dan-x/quickchat")
        self.assertIn("booking needs trust=reply", " ".join(relay.check_contact(f, self.cfg)))
        with open(self.cfg["config_path"]) as h:
            text = h.read()
        self.assertIn("booking needs trust=reply",
                      " ".join(relay.config_now("hob", {"trust": "draft"}, self.cfg, text)[0]))

    def test_r2_reply_shapes_version_zone_and_said(self):
        self.assertEqual(relay.CAL_BOOK_VERSION, "2026-02-25")
        with Patch(CFG=self.cfg):
            self.assertEqual(relay.book_zone(self.hob), "amsterdam time")
        orig = self.cal
        def cal(path, params=None, body=None, version=""):
            if path == "slots":
                return orig(path, params)
            return {"status": "success",
                    "data": [{"uid": "u2", "location": "https://meet.google.com/new-link", "meetingUrl": "https://old"}]}
        self.cal = cal
        self.run_book(f"{at(2, 10).isoformat()} | anna@example.com | Anna")
        self.assertIn("meet: https://meet.google.com/new-link", self.to_lead()[-1])
        said = relay.flag(self.lead, "book-said")
        self.assertNotIn("anna@example.com", said)
        self.assertIn("their email", said)
        self.assertIn("the invite went to their email", self.prompt())


    def test_r3_stray_marker_forms_never_reach_the_chat(self):
        with Patch(CFG=self.cfg, agent_note=lambda n, t, dry=False: self.notes.append(t)):
            for m in ("@@ BOOK: x", "\uff20\uff20\uff22\uff2f\uff2f\uff2b: x", "@@_BOOK: x", "@@B OOK: x"):
                self.assertEqual(relay.book_take(self.lead, m, False), ("", []), m)


    def test_gate_f1_off_or_paused_never_books(self):
        line = f"{at(2, 10).isoformat()} | a@b.co | A"
        for setup in (lambda: relay.flag(self.hob, "paused", "x"), lambda: relay.flag(self.lead, "paused", "x"),
                      lambda: self.hob.update(live=False), lambda: self.lead.update(live=False)):
            relay.flag(self.hob, "paused", "")
            relay.flag(self.lead, "paused", "")
            self.hob["live"] = self.lead["live"] = True
            setup()
            self.run_book(line)
            self.assertIn("off or paused", self.notes[-1])
        self.assertEqual((self.posts, self.to_lead()), ([], []))

    def test_gate_f1_stop_then_restart_books_nothing(self):
        relay.flag(self.lead, "book-request", f"{at(2, 10).isoformat()} | a@b.co | A")  # left by a /stop or restart
        with Patch(CFG=self.cfg, cal_api=self.cal, enqueue=lambda k, fn: fn(),
                   send_text=lambda c, t, **k: self.sent.append((c, t)),
                   agent_note=lambda n, t, dry=False: self.notes.append(t)):
            relay.book_recover_all()
        self.assertEqual((self.posts, self.to_lead()), ([], []))

    def test_gate_f2_an_answer_deliver_held_books_nothing(self):
        booked = []
        def held(j, a, out, dry, state=None, **k):
            state["held"] = True
        with Patch(CFG=self.cfg, OWNER="own@s", cal_api=self.cal, log_thread=lambda *x, **k: None,
                   run_agent=lambda a, p: f"I've updated the lead file.\n@@BOOK: {at(2, 10).isoformat()} | a@b.co | A",
                   deliver=held, mark_sending=lambda *x: None, lead_sync=lambda a: None,
                   book_call=lambda *x, **k: booked.append(x), resume_note=lambda m: "",
                   agent_note=lambda n, t, dry=False: self.notes.append(t), media_text=lambda a, c, m, t, mt: t):
            relay.contact_turn(LEAD_JID, self.lead, "m1", "tue 10", None)
        self.assertEqual(booked, [])
        self.assertIn("held or not sent", self.notes[-1])
        self.assertIsNone(relay.flag(self.lead, "book-request"))

    def test_gate_f2_real_deliver_reports_a_hold(self):
        st = {}
        with Patch(CFG=self.cfg, OWNER="own@s", send_text=lambda c, t, **k: self.sent.append((c, t)),
                   agent_note=lambda n, t, dry=False: self.notes.append(t), log_thread=lambda *x, **k: None,
                   ask=lambda *x, **k: None, sending_text=lambda *x: None):
            relay.deliver(LEAD_JID, self.lead, "@@HOLD\nsee you then", False, state=st)
        self.assertTrue(st.get("held"))
        self.assertEqual(self.to_lead(), [])

    def test_gate_f3_a_2xx_without_success_and_uid_is_unknown(self):
        for answer in ({"status": "error", "error": {"message": "x"}}, {}, {"data": None},
                       {"status": "success", "data": {"meetingUrl": "https://meet.google.com/x"}}):
            relay.flag(self.lead, "booked", "")
            relay.flag(self.hob, "bookings-day", "")  # 4 tries: below the daily cap each time
            orig = self.cal
            self.cal = lambda path, params=None, body=None, version="", answer=answer, orig=orig: (
                orig(path, params) if path == "slots" else answer)
            self.run_book(f"{at(2, 10).isoformat()} | a@b.co | A")
            self.cal = orig
            self.assertIn("unknown", relay.flag(self.lead, "booked"), answer)
            self.assertIn("will confirm", self.to_lead()[-1])
        self.assertFalse(any(t.startswith("booked:") for t in self.to_lead()))

    def test_gate_f5_n1_n2_and_name_cleaning(self):
        def boom(*x, **k):
            raise OSError("send failed")
        base = dict(CFG=self.cfg, OWNER="own@s", cal_api=self.cal, log_thread=lambda *x, **k: None,
                    run_agent=lambda a, p: f"@@BOOK: {at(2, 10).isoformat()} | a@b.co | A",
                    mark_sending=lambda *x: None, lead_sync=lambda a: None, resume_note=lambda m: "",
                    agent_note=lambda n, t, dry=False: self.notes.append(t), media_text=lambda a, c, m, t, mt: t)
        with Patch(**base, deliver=boom):  # N1: a send error clears the request
            with self.assertRaises(OSError):
                relay.contact_turn(LEAD_JID, self.lead, "m1", "tue 10", None)
        self.assertIsNone(relay.flag(self.lead, "book-request"))
        relay.flag(self.lead, "booked", "tue 24 nov 10:00 amsterdam time")
        seen = []  # N2: an already booked chat never gets a request on disk
        with Patch(**base, deliver=lambda j, a, out, dry, **k: seen.append(relay.flag(a, "book-request")),
                   book_call=lambda *x, **k: None):
            relay.contact_turn(LEAD_JID, self.lead, "m1", "tue 10", None)
        self.assertEqual(seen, [None])
        relay.flag(self.lead, "booked", "")
        self.run_book(f"{at(2, 10).isoformat()} | a@b.co | A<script>x</script>")
        self.assertEqual(self.posts[-1][0]["attendee"]["name"], "A script x script")


    def test_n1_deliver_never_shows_a_book_line_to_the_lead(self):
        with Patch(CFG=self.cfg, OWNER="own@s", send_text=lambda c, t, **k: self.sent.append((c, t)),
                   agent_note=lambda n, t, dry=False: self.notes.append(t), log_thread=lambda *x, **k: None,
                   ask=lambda *x, **k: None, sending_text=lambda *x: None, pick_quote=lambda *x, **k: None,
                   pick_react=lambda *x: None):
            relay.deliver(LEAD_JID, self.lead, "sure, see you\n@@BOOK: 2026-11-25T10:00:00+01:00 | a@b.co | A",
                          False)
        self.assertEqual(self.to_lead(), ["sure, see you"])
        self.assertIn("outside the lead's own turn", self.notes[0])
        self.assertEqual(self.posts, [])

    def test_n2_no_cut_note_when_the_resumed_turn_booked(self):
        relay.flag(self.lead, "book-request", "x | a@b.co")
        jobs = []
        with Patch(CFG=self.cfg, enqueue=lambda k, fn: jobs.append(fn),
                   agent_note=lambda n, t, dry=False: self.notes.append(t)):
            relay.book_recover_all()
            relay.flag(self.lead, "booked", "wed 25 nov 10:00 amsterdam time")  # the resumed turn booked first,
            jobs[0]()  # and its confirmation send failed, so its request is still on disk
        self.assertFalse(any("NOT made" in n for n in self.notes))

    def test_n3_refused_file_marks_held_and_status_error_with_uid_is_unknown(self):
        st = {}
        with Patch(CFG=self.cfg, OWNER="own@s", send_text=lambda c, t, **k: self.sent.append((c, t)),
                   agent_note=lambda n, t, dry=False: self.notes.append(t), log_thread=lambda *x, **k: None,
                   sending_text=lambda *x: None):
            relay.deliver(LEAD_JID, dict(self.lead, files=False), "here it is\n@@FILE: x.pdf", False, state=st)
        self.assertTrue(st.get("held"))
        orig = self.cal
        self.cal = lambda path, params=None, body=None, version="": (
            orig(path, params) if path == "slots" else {"status": "error", "data": {"uid": "u1"}})
        self.run_book(f"{at(2, 10).isoformat()} | a@b.co | A")
        self.assertIn("unknown", relay.flag(self.lead, "booked"))


if __name__ == "__main__":
    unittest.main()
