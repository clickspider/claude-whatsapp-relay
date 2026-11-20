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
        def no_db(name):
            raise relay.sqlite3.Error("no bridge in tests")
        return Patch(CFG=self.cfg, OWNER="15551234567@s.whatsapp.net", db=no_db, own_jid=lambda: "972557124198@s.whatsapp.net",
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


if __name__ == "__main__":
    unittest.main()
