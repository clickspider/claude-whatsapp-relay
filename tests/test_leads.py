"""Lead agents (#242): a NEW number whose first text starts with lead_prefix gets its own agent; others stay ignored."""
import csv, json, os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import relay  # noqa: E402
from test_batch_publish import Patch  # noqa: E402
from test_config import write_cfg  # noqa: E402

PREFIX = "Hi Daniel, I came from House of Builders AMS"
HOB = f'''
[[agent]]
name = "hob"
jid = ""
live = true
trust = "reply"
inbox = false
lead_prefix = "{PREFIX}"
leads_per_day = 2
quiet_hours = false
[[agent]]
name = "bob"
jid = "972501234567@s.whatsapp.net"
live = true
'''


class Leads(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        for n in ("hob", "bob"):
            os.makedirs(os.path.join(self.tmp.name, "agents", n))
            with open(os.path.join(self.tmp.name, "agents", n, "RULES.md"), "w") as f:
                f.write(f"{n} rules")
        self.conf = write_cfg(self.tmp.name, HOB)
        self.cfg = relay.load_config(self.conf)
        self.cfg["paths"]["state_dir"] = self.tmp.name
        self.notes, self.jobs = [], []

    def tearDown(self):
        self.tmp.cleanup()

    def patch(self, **kw):
        def no_db(name):  # an empty bridge: no lid map, no messages from the owner
            c = relay.sqlite3.connect(":memory:")
            c.execute("CREATE TABLE messages (chat_jid TEXT, is_from_me BOOLEAN)")
            return c
        kw.setdefault("db", no_db)
        return Patch(CFG=self.cfg, OWNER="15551234567@s.whatsapp.net", own_jid=lambda: "972557124198@s.whatsapp.net",
                     agent_note=lambda n, t, dry=False: self.notes.append((n, t)),
                     enqueue_job=lambda key, fn, msg_id: self.jobs.append(key), **kw)

    def csv_rows(self):
        with open(os.path.join(self.tmp.name, "agents", "hob", "leads.csv"), newline="") as h:
            return list(csv.DictReader(h))

    def test_template_validates_and_bad_templates_do_not(self):
        self.assertEqual(relay.validate(self.cfg)[0], [])
        for bad, word in (('jid = ""', 'jid = "31612345678@s.whatsapp.net"'), ("inbox = false", "inbox = true"),
                          (f'lead_prefix = "{PREFIX}"', 'lead_prefix = "hi"'), ("leads_per_day = 2", "leads_per_day = 0")):
            cfg = relay.load_config(write_cfg(self.tmp.name, HOB.replace(bad, word)))
            self.assertTrue(relay.validate(cfg)[0], word)
        cfg = relay.load_config(write_cfg(self.tmp.name, HOB.replace(f'lead_prefix = "{PREFIX}"\n', "")))
        self.assertTrue(any("jid must look like" in e for e in relay.validate(cfg)[0]))  # no prefix: a normal agent

    def test_prefix_claims_a_new_number_and_only_that(self):
        with self.patch():
            for chat, text, media in (("31611111111@s.whatsapp.net", "hello there", ""),       # no prefix
                                      ("120363000000000001@g.us", PREFIX, ""),                  # a group
                                      ("31611111111@s.whatsapp.net", PREFIX, "image"),           # not a text
                                      ("972501234567@s.whatsapp.net", PREFIX, ""),               # a contact (by_jid wins first)
                                      ("972557124198@s.whatsapp.net", PREFIX, ""),               # the bot itself
                                      ("31611111111@s.whatsapp.net", "I came from House of Builders AMS", "")):
                if chat != "972501234567@s.whatsapp.net":
                    self.assertIsNone(relay.lead_claim(chat, text, media), (chat, text))
            a = relay.lead_claim("31611111111@s.whatsapp.net", "hi daniel  i came from house of builders ams!! 👋 I build X", "")
            self.assertEqual((a["name"], a["lead_of"], a["jid"]), ("hob-31611111111", "hob", "31611111111@s.whatsapp.net"))
            self.assertIs(relay.by_jid("31611111111@s.whatsapp.net"), a)  # the next message routes by jid
            self.assertTrue(a["dir"].endswith("/agents/hob/leads/31611111111"))
            self.assertTrue(a["rules"].endswith("/agents/hob/RULES.md"))
            self.assertEqual(relay.leads()["31611111111@s.whatsapp.net"]["number"], "31611111111")
            self.assertEqual(len(self.notes), 1)
            self.assertIn("New lead +31611111111", self.notes[0][1])
            row = self.csv_rows()[0]
            self.assertEqual((row["number"], row["building"]), ("31611111111", ""))
            relay.route("m2", "31611111111@s.whatsapp.net", "31611111111", "what's next?", "")
            relay.route("m3", "31622222222@s.whatsapp.net", "31622222222", "random spam", "")
            self.assertEqual(self.jobs, ["hob-31611111111"])

    def test_daily_cap_notes_once_and_restart_brings_leads_back(self):
        with self.patch():
            for n in ("31600000001", "31600000002", "31600000003", "31600000004"):
                relay.lead_claim(f"{n}@s.whatsapp.net", PREFIX, "")
            self.assertEqual(len(relay.leads()), 2)
            self.assertEqual([t for _, t in self.notes if "limit" in t].__len__(), 1)
        cfg = relay.load_config(self.conf)
        cfg["paths"]["state_dir"] = self.tmp.name
        with Patch(CFG=cfg):
            relay.lead_load()
            self.assertEqual(relay.by_jid("31600000002@s.whatsapp.net")["name"], "hob-31600000002")
            self.assertIsNone(relay.by_jid("31600000003@s.whatsapp.net"))

    def test_lead_json_syncs_to_csv_with_formula_guard(self):
        with self.patch():
            a = relay.lead_claim("31611111111@s.whatsapp.net", PREFIX, "")
            pass
            with open(os.path.join(a["home"], "lead.json"), "w") as f:
                json.dump({"name": "Noa", "building": "=HYPERLINK(\"x\")\nAI notes app", "stage": "MVP", "number": "999"}, f)
            relay.lead_sync(a)
            row = self.csv_rows()[0]
            self.assertEqual((row["number"], row["name"], row["stage"]), ("31611111111", "Noa", "MVP"))
            self.assertTrue(row["building"].startswith("'="))
            self.assertNotIn("\n", row["building"])
            with open(os.path.join(a["home"], "lead.json"), "w") as f:
                f.write("not json")
            relay.lead_sync(a)  # broken file: no crash, row unchanged
            self.assertEqual(self.csv_rows()[0]["name"], "Noa")

    def test_lead_run_uses_template_rules_own_home_and_cannot_edit_rules(self):
        with self.patch():
            a = relay.lead_claim("31611111111@s.whatsapp.net", PREFIX, "")
            args = relay.agent_args(self.cfg, a, "sid", True)
        self.assertEqual(args[args.index("--append-system-prompt-file") + 1], a["rules"])
        self.assertEqual(args[args.index("--add-dir") + 1], a["home"])
        deny = json.loads(args[args.index("--settings") + 1])["permissions"]["deny"]
        self.assertIn(f"Edit(/{a['rules']})", deny)
        self.assertNotIn(os.path.join(self.tmp.name, "agents", "hob", "leads.csv"), " ".join(args))

    def test_contact_gate_adds_a_lead_agent(self):
        conf = write_cfg(self.tmp.name)  # no agents yet
        cfg = relay.load_config(conf)
        cfg["paths"]["state_dir"] = self.tmp.name
        sent, calls, notes = [], [], []
        line = f"hob | lead | lead_prefix={PREFIX} | quiet_hours=false | turns_per_day=10 | note=House of Builders leads"
        with Patch(CFG=cfg, OWNER="o@s.whatsapp.net", send_text=lambda c, t, quote=None: sent.append(t),
                   agent_note=lambda n, t, dry=False: notes.append(t),
                   api=lambda path, p=None: calls.append((path, p)) or {"message_id": "P1"}):
            for bad in ("hob | lead", f"hob | 972501234567 | lead_prefix={PREFIX}", "hob | lead | lead_prefix=hi\"x"):
                relay.contact_gate_ask(bad)
            self.assertEqual((len(notes), calls), (3, []))
            relay.contact_gate_ask(line)
            self.assertIn('jid = ""', sent[0])
            self.assertIn(f'lead_prefix = "{PREFIX}"', sent[0])
            self.assertIn("inbox = false", sent[0])
            self.assertIn("NEW number", calls[-1][1]["question"])
            relay.on_vote("V1", "o@s.whatsapp.net", "o", "P1", "Add")
            new = relay.load_config(conf)
            hob = [a for a in relay.agents(new) if a["name"] == "hob"]
            self.assertEqual((len(hob), hob[0]["lead_prefix"], hob[0]["jid"]), (1, PREFIX, ""))
            self.assertEqual(relay.validate(new)[0], [])

    def fake_db(self, lid_map=(), chats=()):
        def db(name):
            c = relay.sqlite3.connect(":memory:")
            c.execute("CREATE TABLE whatsmeow_lid_map (lid TEXT, pn TEXT)")
            c.execute("CREATE TABLE chats (jid TEXT, name TEXT)")
            c.execute("CREATE TABLE messages (chat_jid TEXT, is_from_me BOOLEAN)")
            c.executemany("INSERT INTO whatsmeow_lid_map VALUES (?, ?)", lid_map)
            c.executemany("INSERT INTO chats VALUES (?, ?)", chats)
            return c
        return db

    # ---- review round 1 (F1-F10) ----
    def test_F1_paused_template_stops_new_and_old_leads_and_no_nesting(self):
        with self.patch():
            a = relay.lead_claim("31611111111@s.whatsapp.net", PREFIX, "")
            self.assertEqual(a["lead_prefix"], "")  # a lead is never a template
            hob = relay.by_name("hob")[1]
            relay.flag(hob, "paused", "yes")
            self.assertIsNone(relay.lead_claim("31622222222@s.whatsapp.net", PREFIX, ""))
            relay.route("m1", "31611111111@s.whatsapp.net", "31611111111", "still there?", "")
            self.assertEqual(self.jobs, [])
            relay.flag(hob, "paused", "")
            relay.route("m2", "31611111111@s.whatsapp.net", "31611111111", "still there?", "")
            self.assertEqual(self.jobs, ["hob-31611111111"])
            b = relay.lead_claim("31622222222@s.whatsapp.net", PREFIX, "")
            self.assertTrue(b["dir"].endswith("/agents/hob/leads/31622222222"))

    def test_owner_and_a_contact_writing_from_a_lid_are_never_claimed(self):
        db = self.fake_db(lid_map=[("111222333444555", "972501234567@s.whatsapp.net")])
        with self.patch(db=db):
            self.assertIsNone(relay.lead_claim("15551234567@s.whatsapp.net", PREFIX, ""))  # the owner
            self.assertIsNone(relay.lead_claim("111222333444555@lid", PREFIX, ""))          # bob via a LID
            self.assertIsNone(relay.lead_claim("abc@s.whatsapp.net", PREFIX, ""))           # not digits
            a = relay.lead_claim("999888777666555@lid", PREFIX, "")                         # unmapped LID: a lead
            self.assertEqual(a["lead_number"], "999888777666555")

    def test_F3_punctuation_or_short_prefix_is_refused(self):
        for bad in ("----------", "hello there", "!!!! ok ok"):
            cfg = relay.load_config(write_cfg(self.tmp.name, HOB.replace(f'lead_prefix = "{PREFIX}"', f'lead_prefix = "{bad}"')))
            self.assertTrue(any("lead_prefix" in e for e in relay.validate(cfg)[0]), bad)
            self.assertTrue(relay.check_values({"lead_prefix": bad}), bad)

    def test_template_with_trigger_or_checkins_is_refused(self):
        for word in ('trigger = "listen"', "checkins = true", "self_per_day = 2"):
            cfg = relay.load_config(write_cfg(self.tmp.name, HOB.replace("leads_per_day = 2", "leads_per_day = 2\n" + word)))
            self.assertTrue(any("lead agent needs trigger" in e for e in relay.validate(cfg)[0]), word)

    def test_F2_csv_keeps_owner_columns_and_refuses_a_file_without_number(self):
        path = os.path.join(self.tmp.name, "agents", "hob", "leads.csv")
        with open(path, "w", newline="") as h:
            h.write("date,number,name,notes\n2026-11-19,31600000009,Old,CALL HER MONDAY\n")
        with self.patch():
            relay.lead_claim("31611111111@s.whatsapp.net", PREFIX, "")
            rows = self.csv_rows()
            self.assertEqual((rows[0]["notes"], rows[0]["name"], rows[1]["number"]), ("CALL HER MONDAY", "Old", "31611111111"))
            with open(path, "w", newline="") as h:
                h.write("date;number;name\n2026-11-19;31600000009;Old\n")
            relay.lead_claim("31622222222@s.whatsapp.net", PREFIX, "")
            with open(path) as h:
                self.assertEqual(h.read(), "date;number;name\n2026-11-19;31600000009;Old\n")  # untouched
            self.assertTrue(any("Leads CSV not updated" in t for _, t in self.notes))

    def test_contact_turn_writes_lead_json_into_csv_with_the_claimed_number(self):
        sent = []
        with self.patch():
            a = relay.lead_claim("999888777666555@lid", PREFIX, "")

            def run(agent, prompt):
                with open(os.path.join(agent["home"], "lead.json"), "w") as f:
                    json.dump({"name": "Noa", "building": "notes app", "stage": "idea"}, f)
                return "hey"
            later = self.fake_db(lid_map=[("999888777666555", "31611111111@s.whatsapp.net")])
            with Patch(db=later, member=lambda a, s: "", media_text=lambda *x: x[3], log_thread=lambda *x, **k: None,
                       resume_note=lambda m: "", run_agent=run, mark_sending=lambda *m: None,
                       deliver=lambda *x, **k: sent.append(x)):
                relay.contact_turn(a["jid"], a, "m1", "I build a notes app", "")
        rows = self.csv_rows()
        self.assertEqual(len(rows), 1)  # F6: no second row when the LID gets mapped later
        self.assertEqual((rows[0]["number"], rows[0]["name"], rows[0]["building"]), ("999888777666555", "Noa", "notes app"))
        self.assertEqual(len(sent), 1)

    def test_lead_load_skips_a_template_that_left_the_config(self):
        with self.patch():
            relay.lead_claim("31611111111@s.whatsapp.net", PREFIX, "")
        cfg = relay.load_config(write_cfg(self.tmp.name, HOB.split("[[agent]]")[0] + "[[agent]]" + HOB.split("[[agent]]")[2]))
        cfg["paths"]["state_dir"] = self.tmp.name
        with Patch(CFG=cfg):
            relay.lead_load()
            self.assertIsNone(relay.by_jid("31611111111@s.whatsapp.net"))

    def test_F8_template_owner_commands_only_pause_resume_status(self):
        sent = []
        with self.patch(send_text=lambda c, t, quote=None: sent.append((c, t))):
            for arg in ("ok", "intro", "hello there"):
                relay.owner_command("hob", arg)
            relay.owner_command("hob", "pause")
        self.assertTrue(all(c == "15551234567@s.whatsapp.net" for c, _ in sent))
        self.assertEqual(sum("lead agent" in t for _, t in sent), 3)
        self.assertIn("paused", sent[-1][1])

    def test_F7_F9_contact_checks(self):
        with self.patch():
            relay.lead_claim("31611111111@s.whatsapp.net", PREFIX, "")
            for extra in ("trigger=listen", "inbox=true", "self_per_day=3"):
                f, _, err = relay.parse_contact(f"hab | lead | lead_prefix={PREFIX} | {extra}")
                self.assertTrue(any("trigger=all" in e for e in err + relay.check_contact(f, self.cfg)), extra)
            f, _, _ = relay.parse_contact(f"hab | lead | lead_prefix={PREFIX}")
            self.assertFalse(f["use_owner_voice"])  # F4: voice.md stays out of a public prompt
            f, _, err = relay.parse_contact("noa | +31 6 1111 1111")
            self.assertFalse([e for e in err + relay.check_contact(f, self.cfg) if "already" in e])  # F9


class LeadAlso(unittest.TestCase):
    """#242 (Omer, 21 Nov 2026): a free first text that names the group anywhere, in any language, is a lead too."""
    tearDown, patch, fake_db = Leads.tearDown, Leads.patch, Leads.fake_db

    def setUp(self):
        Leads.setUp(self)
        self.cfg = relay.load_config(write_cfg(self.tmp.name, HOB.replace("leads_per_day = 2", 'leads_per_day = 9\nlead_also = "house of builders"')))
        self.cfg["paths"]["state_dir"] = self.tmp.name

    def test_free_text_with_the_phrase_claims_in_any_language_and_form(self):
        self.assertEqual(relay.validate(self.cfg)[0], [])
        with self.patch():
            for n, text in ((31611111111, "היי דניאל! אני עומר, קבוצת house of builders מעניינת אותי :)"),
                            (31622222222, "saw houseofbuilders.nl, can I join?"),
                            (31633333333, "Hoi! Is HOUSE-OF-BUILDERS nog open?"),
                            (31644444444, "שמעתי עלבhouse of builders")):
                self.assertIsNotNone(relay.lead_claim(f"{n}@s.whatsapp.net", text, ""), text)
            for n, text in ((31655555555, "hey daniel, are you free saturday?"),
                            (31666666666, "builders of houses wanted"),
                            (31677777777, "house of builder")):
                self.assertIsNone(relay.lead_claim(f"{n}@s.whatsapp.net", text, ""), text)
            self.assertIsNone(relay.lead_claim("31688888888@s.whatsapp.net", "house of builders", "image"))  # media: never
            a = relay.lead_claim("31699999999@s.whatsapp.net", "house of builders?", "")
            self.assertEqual((a["lead_prefix"], a["lead_also"]), ("", ""))  # a lead is never a template

    def test_lead_also_is_checked(self):
        for bad in ('lead_also = "hob"', 'lead_also = "house\\"of builders"', 'lead_also = "a - b - c - d - e"',
                    'lead_also = "information"', 'lead_also = 12345678901'):
            cfg = relay.load_config(write_cfg(self.tmp.name, HOB.replace("leads_per_day = 2", bad)))
            self.assertTrue(any("lead_also" in e for e in relay.validate(cfg)[0]), bad)
        cfg = relay.load_config(write_cfg(self.tmp.name, HOB.replace(f'lead_prefix = "{PREFIX}"\n', "").replace("leads_per_day = 2", 'lead_also = "house of builders"')))
        self.assertTrue(any("only on a lead agent" in e for e in relay.validate(cfg)[0]))
        self.assertTrue(relay.check_values({"lead_also": "hi"}))
        self.assertTrue(relay.check_values({"lead_also": "information"}))  # r2 F3: 3+ words, like the prefix
        self.assertEqual(relay.check_values({"lead_also": "house of builders"}), [])
        self.assertEqual(relay.parse_keys(["lead_also=house of builders"])[0], {"lead_also": "house of builders"})

    def test_r2_F1_a_chat_the_owner_wrote_in_is_never_claimed(self):
        path = os.path.join(self.tmp.name, "messages.db")
        c = relay.sqlite3.connect(path)
        c.execute("CREATE TABLE messages (chat_jid TEXT, is_from_me BOOLEAN)")
        c.execute("INSERT INTO messages VALUES ('31611111111@s.whatsapp.net', 1)")
        c.execute("INSERT INTO messages VALUES ('31622222222@s.whatsapp.net', 0)")
        c.commit(); c.close()
        with self.patch(db=lambda name: relay.sqlite3.connect(path)):
            self.assertIsNone(relay.lead_claim("31611111111@s.whatsapp.net", "how is the house of builders thing?", ""))
            self.assertIsNone(relay.lead_claim("31611111111@s.whatsapp.net", PREFIX, ""))
            self.assertIsNotNone(relay.lead_claim("31622222222@s.whatsapp.net", "house of builders sounds great", ""))
        def locked(name):
            raise relay.sqlite3.OperationalError("database is locked")
        with self.patch(db=locked):  # r3 R1: cannot check = no claim
            self.assertIsNone(relay.lead_claim("31633333333@s.whatsapp.net", "house of builders sounds great", ""))
        c = relay.sqlite3.connect(path)
        c.execute("INSERT INTO messages VALUES ('31644444444@s.whatsapp.net', 1)")
        c.commit(); c.close()
        mapped = self.fake_db(lid_map=[("999888777666555", "31644444444@s.whatsapp.net")])
        def both(name):  # the lid map from fake_db, the owner's message under the phone jid from path
            return relay.sqlite3.connect(path) if name == "messages.db" else mapped(name)
        with self.patch(db=both):  # r3 R2: a LID chat of a person the owner wrote to by phone
            self.assertIsNone(relay.lead_claim("999888777666555@lid", "house of builders?", ""))

    def test_r2_F4_lead_also_on_a_normal_agent_is_refused_before_the_poll(self):
        err, _, _ = relay.config_now("bob", {"lead_also": "house of builders"}, self.cfg, relay.read(self.conf))
        self.assertTrue(any("only on a lead agent" in e for e in err))
        err, _, _ = relay.config_now("hob", {"lead_also": "house of builders"}, self.cfg, relay.read(self.conf))
        self.assertEqual(err, [])
        f, _, e = relay.parse_contact("noa | +31 6 1111 1111 | lead_also=house of builders")
        self.assertTrue(any("only on a lead agent" in x for x in e + relay.check_contact(f, self.cfg)))


if __name__ == "__main__":
    unittest.main()
