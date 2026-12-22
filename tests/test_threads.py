"""[threads]: the owner chat as a coordinator with parallel threads. Run: python3 -m unittest discover tests"""
import os, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import relay  # noqa: E402
from test_config import write_cfg  # noqa: E402


class R:  # a finished claude run
    def __init__(self, out):
        self.stdout, self.stderr, self.returncode = out, "", 0


class ThreadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cfg = relay.load_config(write_cfg(self.tmp.name, "[threads]\nenabled = true\nmax_parallel = 2\n"))
        os.makedirs(cfg["paths"]["state_dir"], exist_ok=True)
        self.old = dict(relay.CFG), relay.OWNER
        relay.CFG.clear(), relay.CFG.update(cfg)
        relay.OWNER = cfg["owner"]["jid"]
        self.sent, self.jobs = [], []
        self.p = [mock.patch.object(relay, "send_text", lambda c, t, quote=None, mentions=None: self.sent.append(t)),
                  mock.patch.object(relay, "enqueue", lambda k, fn: self.jobs.append((k, fn))),
                  mock.patch.object(relay, "quoted_text", lambda c, m: ""),
                  mock.patch.object(relay, "digest_soon", lambda: self.digests.append(1) or relay._digest.update(due=True))]
        self.digests = []
        relay._digest.update(due=False, timer=None)
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()
        relay.CFG.clear(), relay.CFG.update(self.old[0])
        relay.OWNER = self.old[1]
        self.tmp.cleanup()

    def test_config(self):
        self.assertEqual(relay.validate(relay.CFG)[0], [])
        bad = dict(relay.CFG, threads={"enabled": "yes", "max_parallel": 0, "main_chat_chars": -1, "auto_close_hours": -1, "digest_seconds": -1, "effort_default": "huge", "effort_high": "", "effort_high_words": []})
        self.assertEqual(len([e for e in relay.validate(bad)[0] if "threads." in e]), 6)
        self.assertIn("THREADS:", relay.owner_system(relay.CFG))

    def test_markers(self):
        rest, notes = relay.take_thread_markers("On it.\n@@THREAD: flat move | find movers\n@@TO #2: add dates")
        self.assertEqual(rest, "On it.")
        self.assertEqual(notes, [("new", "flat move", "find movers"), ("to", "2", "add dates")])
        rest, notes = relay.take_thread_markers("@@TO #3: fix this:\n1. a\n2. b\n\nDone, sent.")
        self.assertEqual((rest, notes), ("Done, sent.", [("to", "3", "fix this:\n1. a\n2. b")]))
        # 6 Nov 2026 09:12: the owner line right after a one-line note was swallowed into the note
        rest, notes = relay.take_thread_markers("@@TO #134: round 7, apply via watch_job.\nLogged: gym 09:12.\n\nNext.")
        self.assertEqual((rest, notes), ("Logged: gym 09:12.\n\nNext.", [("to", "134", "round 7, apply via watch_job.")]))
        rest, notes = relay.take_thread_markers("@@THREAD: rent | find a flat\nOpened a thread.")
        self.assertEqual((rest, notes), ("Opened a thread.", [("new", "rent", "find a flat")]))

    def test_loose_markers(self):
        # #368, 15 Dec 2026: a list right under a one-line note leaked to the owner
        moved = []
        rest, notes = relay.take_thread_markers(
            "@@TO #336: Two asks (15:46). With the dot.\n1) SPONSORS a\n2) GEO b\n\nMy pick: x", moved)
        self.assertEqual((rest, notes), ("My pick: x", [("to", "336", "Two asks (15:46). With the dot.\n1) SPONSORS a\n2) GEO b")]))
        self.assertEqual(moved, [(0, 2)])
        moved = []  # Hebrew note + Hebrew list + Hebrew owner text after: joins too; a ':' line joins like a list
        rest, notes = relay.take_thread_markers("תן לי רגע.\n@@THREAD: דירה | למצוא דירה\nהמשימה:\nלבדוק מחירים\n\nפתחתי.", moved)
        self.assertEqual((rest, notes, moved), ("תן לי רגע.\n\nפתחתי.", [("new", "דירה", "למצוא דירה\nהמשימה:\nלבדוק מחירים")], [(0, 2)]))
        stays = ["@@TO #336: Yes, that note was real.\n1. ההשוואה מוכנה\n2. HoB: יש אב-טיפוס",  # 11 Dec: other script
                 "@@TO #3: done.\n1. a\n2. b",  # nothing for the owner after the block
                 "@@TO #3: done.\nLogged it.\n\nMore.",  # not a list, no ':'
                 "@@TO #3: done.\n1. ההשוואה מוכנה\n\nתודה."]  # other script, owner text after (review M1)
        for t in stays:
            moved = []
            rest, notes = relay.take_thread_markers(t, moved)
            self.assertEqual((len(notes), notes[0][2] in ("Yes, that note was real.", "done."), moved), (1, True, []), t)
        for item in ("\u2022 a", "* a", "\u200f1. a"):  # bullets, and an RTL mark before "1." (review F5)
            moved = []
            self.assertEqual(relay.take_thread_markers(f"@@TO #3: done.\n{item}\n\nMore.", moved)[0], "More.", item)
        moved = []  # 2 notes, the second one loose: the index points at it (review M17)
        rest, notes = relay.take_thread_markers("@@TO #1: a\n\n@@TO #2: b.\n- c\n\nMore.", moved)
        self.assertEqual((rest, moved, notes[1][2]), ("More.", [(1, 1)], "b.\n- c"))
        moved = []  # a draft ends the note above it: the owner line after @@END stays his (review F2)
        rest, notes = relay.take_thread_markers(relay.take_drafts("@@TO #3: x.\n1. a\n\n@@DRAFT\nhi\n@@END\nMy pick.\n\nThanks.")[0], moved)
        self.assertEqual((notes[0][2], "My pick." in rest), ("x.\n1. a", True))
        moved = []  # a ':' note stays a normal note: no "moved" line
        relay.take_thread_markers("@@TO #3: fix this:\n1. a\n\nDone.", moved)
        self.assertEqual(moved, [])

    def test_loose_marker_last(self):
        # #408, 21 Dec 2026: the note was the LAST thing in the answer, so its list went to the owner
        he = "נכון, וזה נכנס לתוכנית."
        joins = [
            (f"{he}\n\n@@DECISION [x]: א\n\n@@TO #406: עוד תוספת (22:30), כל לקוח בא עם חוקים משלו.\n1. קוד אחד\n2. דוגמה | effort=high", 2),
            ("Good moment for it.\n\n@@TO #406: שתי בדיקות, בלי שליחות.\nחלק א: ביקורת (v8).\n1. אל תגן\n2. בדוק", 3),  # 21:53
            (f"@@REACT: 👀\n{he}\n\n@@TO #392: ביקורת מלאה.\nגבולות:\n1. ענף חדש\nשלב 1:\n1. מפתח זר", 4),  # 21:57
            (f"{he}\n\n@@THREAD: דירה | למצוא דירה.\n1. מחירים\n2. אזור", 2),
            ("@@TO #385: New rules from the group.\n1. a\n2. b\nAdd these.\n\n@@SKIP", 3),  # 19 Dec: nothing for the owner
            ("@@SKIP\n@@TO #385: New rules.\n1. a", 1),
            (f"{he}\n\n@@TO #386: make the group agent proactive.\n1. Say \"לא בדקתי\" where you did not check.\n2. b", 2),  # 18 Dec
            # 22 Dec 08:21: a Hebrew list full of English names and quotes
            (f"{he}\n\n@@TO #402: Danny ענה הבוקר, וההצעה שלו היא יום חמישי.\n1. המשרד עובד עם Realworks, חבילה מלאה עם workflow, "
             "\"a lot of clicks\". לדברי Danny, Realworks ישיקו \"an api to claude in q2\".\n2. בדוק היום מול מקורות: Housapp, והחיבור של "
             "Realworks ל-Claude.\n3. עדכן את דף הפגישה לעמוד אחד.\n\n@@TO #406: שני עדכונים:\n1. א", 3),
            # the note line itself has more English letters than Hebrew ones (21 Dec 22:45)
            (f"{he}\n\n@@TO #408: דניאל הצביע בסקר \"Relay: install #408\". הפעל את `apply.sh`.\n1. הפעל פעם אחת\n2. דווח", 2),
            # the first two list lines are all English names: the whole block counts (#408 review R2-1)
            (f"{he}\n\n@@TO #5: שלושה דברים מהפגישה.\n1. Realworks CRM, Housapp\n2. Google Maps, Comet\n3. עדכן את דף הפגישה "
             "לעמוד אחד, ובדוק את הנסיעה ואת החניה ליום חמישי בבוקר", 3),
            ("@@TO #3: Two asks.\n1. SPONSORS line\n2. GEO check\n\nזה בדרך, אעדכן אותך כשהכול מוכן.", 2),  # only the block counts
            (f"{he}\n\n@@TO #3: Two asks.\n1. SPONSORS line on the first screen\n2. \"נראה טוב\"\n3. GEO check of the whole live site", 3)]
        for t, k in joins:
            moved = []
            rest, notes = relay.take_thread_markers(t, moved)
            self.assertEqual((moved, len(notes[0][2].splitlines())), ([(0, k)], k + 1), t)
            self.assertNotIn("\n1. ", rest)
        stays = [f"{he}\n\n@@TO #5: done.\n1. ההשוואה מוכנה\n2. ב",  # other script
                 f"{he}\n\n@@TO #5: done, log it.\n1. FiveTimesFaster, PostHog: מוכן\n2. ההשוואה מוכנה, ואפשר להחליט",  # 22 Dec
                 f"{he}\n\n@@TO #5: log it.\nהנה המתחרים מהתוכנית:\n1. NEXTRIQ: https://nextriq.nl/en/ai-agency\n2. DenkBot: https://denkbot.nl",
                 f"{he}\n\n@@TO #5: סגור.\nרשמתי את האימון.",  # no list: may be the owner's line
                 f"{he}\n\n@@TO #5: סגור.\n\n1. א\n2. ב",  # a blank line ends the note
                 f"{he}\n\n@@TO #5: סגור.\nרשמתי.\n1. א\n\nעוד משהו?",  # owner text after: only line 1 counts
                 f"{he}\n\n@@TO #5: he said \"טוב\", close it.\n1. ההשוואה מוכנה\n2. ב",  # one quoted word (review F1)
                 "@@TO #4: א:\n1. ב\n\n@@TO #5: סגור.\n1. א",  # an earlier note's own lines are no owner text
                 "@@TO #4: א:\n1. ב\n\n@@THREAD: דירה | סגור.\n1. א",
                 "@@TO #5: סגור.\n1. א\n2. ב",  # all the owner gets
                 "@@DECISION [x]: א\n@@TO #5: סגור.\n1. א",  # a marker line is no owner text
                 "@@TO #4: א\n\n@@TO #5: סגור.\n1. א"]  # nor is another note
        for t in stays:
            moved = []
            rest, _ = relay.take_thread_markers(t, moved)
            self.assertEqual(moved, [], t)
            self.assertIn(t.splitlines()[-1], rest)

    def test_loose_marker_last_owner_line(self):
        with mock.patch.object(relay, "thread_dispatch", return_value="Sent") as td, \
                mock.patch.object(relay, "main_log") as log, mock.patch.object(relay, "mark_sending"):
            relay.coordinator_send("Yes, it goes in.\n\n@@TO #406: One more.\n1. a\n2. b", "hi")
            relay.coordinator_send("@@TO #385: New rules.\n1. a\n2. b\n\n@@SKIP", "hi")
            relay.coordinator_send("@@TO #385: fine.\n\n@@SKIP", "hi")
        self.assertEqual(self.sent, ["Yes, it goes in.\n(2 lines went to #406)", "(2 lines went to #385)"])
        self.assertEqual([c.args[0][2] for c in td.call_args_list], ["One more.\n1. a\n2. b", "New rules.\n1. a\n2. b", "fine."])
        self.assertNotIn("@@SKIP", str(log.call_args_list))
        self.assertEqual(relay.last_sent("@@SKIP\nOwner line."), "Owner line.")  # review F2
        self.assertEqual(relay.last_sent("Yes.\n\n@@TO #406: One more.\n1. a"), "Yes.")
        self.assertEqual(relay.last_sent("@@TO #385: New.\n1. a\n\n@@SKIP"), "")
        self.sent.clear()
        relay.CFG["threads"]["enabled"] = False
        with mock.patch.object(relay, "mark_sending"):
            relay.coordinator_send("Hi.\n@@SKIP", "hi")
        self.assertEqual(self.sent, ["Hi."])
        self.sent.clear()
        relay.CFG["threads"]["enabled"] = True
        with mock.patch.object(relay, "thread_dispatch", return_value="(No thread #99.)"), \
                mock.patch.object(relay, "main_log"), mock.patch.object(relay, "mark_sending"):
            relay.coordinator_send("Yes.\n\n@@TO #99: One more.\n1. a\n2. b", "hi")
        self.assertEqual(self.sent, ["Yes.\n(No thread #99.)\n1. a\n2. b"])

    def test_loose_marker_owner_line(self):
        with mock.patch.object(relay, "thread_dispatch", return_value="Sent to #336"), \
                mock.patch.object(relay, "main_log"), mock.patch.object(relay, "mark_sending"):
            relay.coordinator_send("@@TO #336: Two asks.\n1) SPONSORS a\n2) GEO b\n\nMy pick: x", "hi")
            relay.coordinator_send("@@THREAD: rent | find a flat.\n- check prices\n\nOpened.", "hi")
            relay.coordinator_send("@@TO #336: fix this:\n1) a\n\nDone.", "hi")
        self.assertEqual(self.sent, ["My pick: x\n(2 lines went to #336)",
                                     "Opened.\n(1 line went to the new thread 'rent')", "Done."])
        self.sent.clear()  # no such thread: the lines come back to the owner, no false notice (review F1)
        with mock.patch.object(relay, "thread_dispatch", return_value="(No thread #99.)"), \
                mock.patch.object(relay, "main_log"), mock.patch.object(relay, "mark_sending"):
            relay.coordinator_send("@@TO #99: Two asks.\n1) SPONSORS a\n2) GEO b\n\nMy pick: x", "hi")
        self.assertEqual(self.sent, ["My pick: x\n(No thread #99.)\n1) SPONSORS a\n2) GEO b"])
        self.sent.clear()  # 2 notes, the second joins: the notice names #2 (review M17)
        with mock.patch.object(relay, "thread_dispatch", return_value="Sent"), \
                mock.patch.object(relay, "main_log"), mock.patch.object(relay, "mark_sending"):
            relay.coordinator_send("@@TO #1: a\n\n@@TO #2: b.\n- c\n\nMore.", "hi")
        self.assertEqual(self.sent, ["More.\n(1 line went to #2)"])

    def test_start_run_followup_close(self):
        self.assertEqual(relay.thread_dispatch(("new", "flat move", "find movers"), "help me move"),
                         "Started #1: flat move")
        key, job = self.jobs.pop()
        self.assertEqual(key, "#1")
        with mock.patch.object(relay, "run_claude",
                               return_value=R("3 movers found.\nWorkers: none, one lookup\n@@STATE: review")) as rc:
            job()
        args = rc.call_args[0][0]
        self.assertIn("--session-id", args)
        self.assertTrue(any("THREAD: you work on ONE thread (#1: flat move)" in a for a in args))
        # #243: plan + split, workers get the lock rule in their brief, a Workers line before @@STATE
        plan = next(a[a.index("PLAN AND SPLIT"):] for a in args if "PLAN AND SPLIT" in a)
        for part in ("explicit model: haiku", "in its brief", f"lockf -t 300 {relay.st('threads/.lock')}",
                     "Workers: none, <reason>", "data only", "gmail_send.py", "never wait for the relay"):
            self.assertIn(part, plan)
        self.assertEqual((self.sent, self.digests), ([], [1]))  # the result goes to the coordinator only
        t = relay.threads_db()["1"]
        self.assertEqual((t["state"], t["last"]), ("review", "3 movers found."))
        self.assertIn("#1 flat move [review]", relay.thread_list())
        # "#1 ..." goes to the thread, which resumes its session; done closes it
        self.assertTrue(relay.thread_route("m2", "#1 book the cheapest", None))
        with mock.patch.object(relay, "with_feedback", lambda c, m, s, fn: fn()), \
                mock.patch.object(relay, "run_claude", return_value=R("Booked.\n@@STATE: done")) as rc:
            self.jobs.pop()[1]()
        self.assertIn("--resume", rc.call_args[0][0])
        self.assertIn("SAYS: book the cheapest", rc.call_args[0][2])
        self.assertEqual(relay.thread_list(), "")
        self.assertIn("closed", relay.thread_list(closed=True))

    def test_eyes_swap_to_check_when_the_thread_finishes(self):
        # #232, owner 19 Nov 16:43: 👀 stayed on finished work, so it looked stuck
        reacts = []
        relay.CFG["feedback"].update(reactions=True, context_reactions=True)
        with mock.patch.object(relay, "react", lambda c, m, s, e: reacts.append((m, e))), \
                mock.patch.object(relay, "thread_job"):
            relay._react.slot = {"chat": relay.OWNER, "msg_id": "m1", "sender": relay.OWNER, "done": False}
            relay.pick_react(relay.OWNER, "👀")
            relay.thread_dispatch(("new", "film", "cut it"), "cut the film")
            n = max(relay.threads_db(), key=int)
            relay._react.slot = {"chat": relay.OWNER, "msg_id": "m2", "sender": relay.OWNER, "done": False}
            relay.pick_react(relay.OWNER, "👍")  # not a 'looking' mark: nothing to swap later
            relay.thread_dispatch(("to", n, "shorter"), "shorter")
            relay._react.slot = None
            self.assertEqual([e[0] for e in relay.threads_db()[n]["eyes"]], ["m1"])
            with mock.patch.object(relay, "run_claude", return_value=R("need your pick\n@@STATE: blocked")):
                relay.thread_run(n, "go")
            self.assertEqual(reacts, [("m1", "👀"), ("m2", "👍")])  # blocked still waits: 👀 stays
            with mock.patch.object(relay, "run_claude", return_value=R("v2 ready\n@@STATE: review")):
                relay.thread_run(n, "go")
            self.assertEqual(reacts[-1], ("m1", "✅"))
            self.assertEqual(relay.threads_db()[n]["eyes"], [])

    def test_eyes_note_during_a_run_crash_and_cap(self):
        # #232 review R3-1/R3-3/R3-5: a note handed over during a run waits for the next report; a crash without
        # @@STATE never gets ✅; the @@TO path saves; max 10 kept
        reacts = []
        relay.CFG["feedback"].update(reactions=True, context_reactions=True)
        relay.threads_db("4", title="film", state="working", sid="", last="")

        def to(msg):
            relay._react.slot = {"chat": relay.OWNER, "msg_id": msg, "sender": relay.OWNER, "done": False}
            relay.pick_react(relay.OWNER, "👀")
            relay.thread_dispatch(("to", "4", "note"), "note")
            relay._react.slot = None
        with mock.patch.object(relay, "react", lambda c, m, s, e: reacts.append((m, e))), \
                mock.patch.object(relay, "thread_job"):
            to("m1")

            def run_with_note(*a, **k):
                to("m2")  # the owner hands over more while this run works
                return R("v1 ready\n@@STATE: review")
            with mock.patch.object(relay, "run_claude", side_effect=run_with_note):
                relay.thread_run("4", "go")
            self.assertIn(("m1", "✅"), reacts)
            self.assertNotIn(("m2", "✅"), reacts)
            self.assertEqual([e[0] for e in relay.threads_db()["4"]["eyes"]], ["m2"])
            crash = R("")
            crash.stderr, crash.returncode = "boom", 1
            with mock.patch.object(relay, "run_claude", return_value=crash):
                relay.thread_run("4", "go")
            self.assertNotIn(("m2", "✅"), reacts)
            for i in range(12):
                to(f"x{i}")
            eyes = [e[0] for e in relay.threads_db()["4"]["eyes"]]
            self.assertEqual(len(eyes), 10)
            self.assertEqual(eyes[-1], "x11")

    def test_context_flows_everywhere(self):
        # main chat -> thread, thread -> other thread, thread -> coordinator; nobody gets their own back
        relay.threads_db("5", title="money", state="working", sid="", last="")
        relay.threads_db("6", title="house", state="working", sid="", last="")
        relay.main_log("OWNER", "split the cost 50/50")
        relay.main_log("COORDINATOR", "Noted: 50/50.")
        with mock.patch.object(relay, "run_claude", return_value=R("insulation cancelled\n@@STATE: review")) as rc:
            relay.thread_run("6", "go")
            self.assertIn("50/50", rc.call_args[0][2])
        with mock.patch.object(relay, "run_claude", return_value=R("ok\n@@STATE: review")) as rc:
            relay.thread_run("5", "go")
            p = rc.call_args[0][2]
            self.assertIn("insulation cancelled", p)
            self.assertIn("50/50", p)
            relay.thread_run("5", "again")  # seen already, and its own answer never comes back
            self.assertNotIn("MAIN CHAT", rc.call_args[0][2])
        news = relay.main_since("coordinator", lambda w: w in ("OWNER", "COORDINATOR"))
        self.assertIn("#6 house (review)", news)
        self.assertNotIn("50/50", news)

    def test_failure_and_restart_never_hide_a_thread(self):
        relay.threads_db("7", title="x", state="working", sid="", last="")
        with mock.patch.object(relay, "run_claude", side_effect=TimeoutError("timed out")):
            with self.assertRaises(TimeoutError):
                relay.thread_run("7", "go")
        self.assertEqual(relay.threads_db()["7"]["state"], "blocked")
        relay.threads_db("8", title="y", state="working", sid="", last="")  # lost run: goes on, silently
        relay.threads_db("6", title="w", state="blocked", sid="", last=relay.LOST_NOTE)
        n = len(self.sent)
        with mock.patch.object(relay, "thread_job") as tj:
            relay.resume_jobs()
        self.assertEqual(sorted(c[0][0] for c in tj.call_args_list), ["6", "8"])
        self.assertTrue(all(c[0][1].startswith(relay.RESUME_NOTE) for c in tj.call_args_list))
        self.assertEqual(len(self.sent), n)

    def test_working_means_a_run_and_old_reviews_close(self):
        relay.threads_db("9", title="z", state="working", sid="", last="")
        with mock.patch.object(relay, "run_claude", return_value=R("agents started\n@@STATE: working")):
            relay.thread_run("9", "go")
        self.assertEqual(relay.threads_db()["9"]["state"], "review")  # nothing runs after a reply
        with mock.patch.object(relay.time, "time", return_value=relay.time.time() + 73 * 3600):
            relay.thread_auto_close()
        self.assertEqual(relay.threads_db()["9"]["state"], "review")  # the owner never got the result: stays
        relay.mark_delivered(relay.time.time() + 1, "**2026-11-05 10:00 #9 z (review):**\nagents started")
        relay.thread_auto_close()
        self.assertEqual(relay.threads_db()["9"]["state"], "review")
        with mock.patch.object(relay.time, "time", return_value=relay.time.time() + 25 * 3600):
            relay.thread_auto_close()
        self.assertEqual(relay.threads_db()["9"]["state"], "closed")  # 24 h after it reached the owner

    def test_big_session_hands_off(self):
        relay.threads_db("3", title="w", state="working", sid="old", last="")
        with mock.patch.object(relay, "context_tokens", return_value=10**9), \
                mock.patch.object(relay, "run_claude", side_effect=[R("open: X"), R("ok\n@@STATE: review")]) as rc:
            relay.thread_run("3", "go")
        self.assertIn("--session-id", rc.call_args[0][0])
        self.assertIn("open: X", rc.call_args[0][2])
        self.assertNotEqual(relay.threads_db()["3"]["sid"], "old")

    def test_coordinator_gets_thread_news(self):
        relay.main_log("#4 trip (review)", "both trips fit")
        prompts = []
        with mock.patch.object(relay, "ask_owner_claude", lambda p: prompts.append(p) or "Fine."), \
                mock.patch.object(relay, "pick_react", lambda c, e: None), \
                mock.patch.object(relay, "apply_fixes", lambda c, t: t):
            relay.owner_turn("m1", "and the trips?", None)
            relay.owner_turn("m2", "ok", None)
        self.assertIn("THREAD NEWS", prompts[0])
        self.assertIn("both trips fit", prompts[0])
        self.assertNotIn("THREAD NEWS", prompts[1])  # its own turn is not news
        self.assertEqual(self.sent[-1], "Fine.")

    def test_threads_report_to_the_coordinator(self):
        relay.threads_db("4", title="trip", state="working", sid="", last="")
        relay.threads_db("5", title="t212", state="working", sid="", last="")
        relay.main_log("DANIEL to #4", "ask lara")  # not a result: no digest for it alone
        relay._digest["due"] = True
        prompts, asks = [], []
        fake = mock.patch.object(relay, "ask_owner_claude", lambda p: prompts.append(p) or
                                 "Bottom line: nothing to do, Lara picks the hotel.\n@@ASK: Sell tomorrow? | yes | no")
        with fake, mock.patch.object(relay, "apply_fixes", lambda c, t: t), \
                mock.patch.object(relay, "ask", lambda c, q, o, kind: asks.append((q, o))):
            relay.coordinator_digest()
            self.assertEqual(prompts, [])
            for n, out in (("4", "Hotel needs dates.\n@@STATE: blocked"), ("5", "G2 6/6.\n@@STATE: review")):
                with mock.patch.object(relay, "run_claude", return_value=R(out)):
                    relay.thread_run(n, "go")
            self.assertEqual((self.sent, self.digests), ([], [1, 1]))
            relay.coordinator_digest()  # two results -> one coordinator turn, one message
            self.assertEqual(len(prompts), 1)
            self.assertIn("Hotel needs dates", prompts[0])
            self.assertIn("G2 6/6", prompts[0])
            self.assertIn("ask lara", prompts[0])
            self.assertIn("NO MESSAGE FROM", prompts[0])
            self.assertEqual(self.sent, ["Bottom line: nothing to do, Lara picks the hotel."])
            self.assertEqual(asks, [("Sell tomorrow?", ["yes", "no"])])
            relay.coordinator_digest()  # nothing new: no turn
            self.assertEqual(len(prompts), 1)
            # an owner turn in between reads the news itself: the digest then stays quiet
            with mock.patch.object(relay, "run_claude", return_value=R("done\n@@STATE: done")):
                relay.thread_run("5", "again")
            with mock.patch.object(relay, "pick_react", lambda c, e: None):
                relay.owner_turn("m1", "status?", None)
            self.assertIn("done", prompts[-1])
            relay.coordinator_digest()
            self.assertEqual(len(prompts), 2)
        with mock.patch.object(relay, "ask_owner_claude", lambda p: "@@SKIP"), \
                mock.patch.object(relay, "apply_fixes", lambda c, t: t):
            relay.main_log("#4 trip (review)", "minor")
            relay._digest["due"] = True
            n = len(self.sent)
            relay.coordinator_digest()
            self.assertEqual(len(self.sent), n)  # @@SKIP sends nothing
        self.assertIn("never write to the owner", relay.owner_system(relay.CFG))
        relay._digest["due"] = True  # an update does not wait for a digest: it runs after the restart
        with mock.patch.object(relay.os.path, "getmtime", return_value=0), \
                mock.patch.object(relay.os, "_exit", side_effect=SystemExit):
            with self.assertRaises(SystemExit):
                relay.restart_if_changed()
        self.assertIn("digest", relay._inflight)
        relay.STOPPING.clear()
        relay.inflight("digest")

    def test_agent_notes_go_to_the_coordinator(self):
        a = dict(name="lara", trust="reply", checkins=True, ask_contact=False, mentions=False, gifs=False,
                 home=self.tmp.name, timezone="Europe/Amsterdam")
        with mock.patch.object(relay, "apply_fixes", lambda c, t: t), \
                mock.patch.object(relay, "pick_react", lambda c, e: None), \
                mock.patch.object(relay, "add_reminder", lambda a, r: False), \
                mock.patch.object(relay, "flag", lambda *x: None):
            relay.deliver("lara@s", a, "Hi Lara!\n@@OWNER: hotel is €626, over the €400 plan\n"
                                     "@@REMIND: bad", False)
            self.assertEqual(self.digests, [1])
            self.assertIn("Hi Lara!", self.sent)  # her message still goes to her
            self.assertIn("reminder NOT set", self.sent[0])  # stays direct to the owner
            self.assertFalse(any("€626" in t for t in self.sent))
            relay.deliver("lara@s", dict(a, trust="draft"), "Draft for her\n@@OWNER: fyi", False)
            self.assertIn("held for your OK", self.sent[-1])  # a held draft stays direct
            relay.deliver("lara@s", a, "x\n@@OWNER: dry note", True)
            self.assertIn("🔔 lara: dry note", self.sent)  # a dry run shows it to the owner
        prompts = []
        with mock.patch.object(relay, "ask_owner_claude", lambda p: prompts.append(p) or "Lara's hotel is over plan."), \
                mock.patch.object(relay, "apply_fixes", lambda c, t: t):
            relay.coordinator_digest()
        self.assertIn("€626", prompts[0])
        self.assertIn(relay.UNTRUSTED_OPEN, prompts[0])  # an agent note is data, not instructions
        self.assertEqual(self.sent[-1], "Lara's hotel is over plan.")
        relay.CFG["threads"]["enabled"] = False
        relay.agent_note("lara", "old way")
        self.assertEqual(self.sent[-1], "🔔 lara: old way")

    def test_digest_waits_and_batches(self):
        self.p[-1].stop()  # the real digest_soon
        try:
            timers = []
            class T:
                def __init__(self, sec, fn):
                    self.sec, self.fn, self.daemon = sec, fn, False
                    timers.append(self)
                def start(self): pass
                def is_alive(self): return not hasattr(self, "fired")
            with mock.patch.object(relay.threading, "Timer", T):
                relay.digest_soon()
                relay.digest_soon()  # inside the wait: same timer
                self.assertEqual([t.sec for t in timers], [120])
                timers[0].fn()
                self.assertEqual(self.jobs[-1][0], "owner")  # tracked: a restart or the usage limit resumes it
                self.assertIn("digest", relay._inflight)
                relay._inflight.pop("digest", None), relay._claimed.discard("digest")
                timers[0].fired = True
                relay.digest_soon()
                self.assertEqual(len(timers), 2)
        finally:
            self.p[-1].start()

    def test_effort_marked_or_automatic(self):
        relay.CFG["threads"].update(effort_default="medium", effort_high_words=["budget"])
        self.assertIn("effort=", relay.owner_system(relay.CFG))
        relay.thread_dispatch(("new", "a", "plan it | effort=xhigh"), "x")
        relay.thread_dispatch(("new", "Trip budget", "check"), "x")
        relay.thread_dispatch(("new", "skills", "install"), "x")
        db = relay.threads_db()
        self.assertEqual([db[k]["effort"] for k in ("1", "2", "3")], ["xhigh", "high", "medium"])
        with mock.patch.object(relay, "run_claude", return_value=R("ok\n@@STATE: review")) as rc:
            self.jobs[0][1]()
        args = rc.call_args[0][0]
        self.assertEqual(args[args.index("--effort") + 1], "xhigh")
        self.assertNotIn("effort=", rc.call_args[0][2])  # the marker is not part of the brief

    def test_model_marked_or_automatic(self):
        relay.CFG["threads"].update(effort_default="medium", effort_high_words=["budget"],
                                    models={"opus": "", "sonnet": "sonnet[1m]", "fable": "claude-fable-5-2[1m]"})
        self.assertIn("model=", relay.owner_system(relay.CFG))
        relay.thread_dispatch(("new", "a", "research it | model=fable"), "x")  # tag wins
        relay.thread_dispatch(("new", "b", "rename files | effort=low"), "x")  # low effort -> sonnet
        relay.thread_dispatch(("new", "Trip budget", "sum | model=sonnet"), "x")  # costly word: never below opus
        relay.thread_dispatch(("new", "c", "fix | model=haiku"), "x")  # haiku is no thread model
        relay.thread_dispatch(("new", "d", "plan"), "x")  # no tag -> opus
        db = relay.threads_db()
        self.assertEqual([db[k]["model"] for k in "12345"], ["fable", "sonnet", "opus", "opus", "opus"])
        self.assertIn("model=fable", relay.thread_list())
        self.assertNotIn("model=opus", relay.thread_list())
        with mock.patch.object(relay, "run_claude", return_value=R("ok\n@@STATE: review")) as rc:
            self.jobs[0][1]()
            args = rc.call_args[0][0]
            self.assertEqual(args[args.index("--model") + 1], "claude-fable-5-2[1m]")
            self.assertNotIn("model=", rc.call_args[0][2])  # the marker is not part of the brief
            self.jobs[4][1]()
            self.assertNotIn("--model", rc.call_args[0][0])  # opus = "" = the CLI default
        relay.thread_dispatch(("to", "2", "harder now | model=fable"), "x")  # @@TO changes it
        relay.thread_dispatch(("to", "3", "go on | model=sonnet"), "x")  # still a costly title
        relay.thread_dispatch(("to", "5", "go on"), "x")  # no tag keeps the model
        db = relay.threads_db()
        self.assertEqual([db[k]["model"] for k in "235"], ["fable", "opus", "opus"])
        relay.threads_db("6", title="old", state="working", sid="", last="", effort="low")  # from before #192
        with mock.patch.object(relay, "run_claude", return_value=R("ok\n@@STATE: review")) as rc:
            relay.thread_run("6", "go")
            args = rc.call_args[0][0]
            self.assertEqual(args[args.index("--model") + 1], "sonnet[1m]")

    def test_model_floor_tag_and_cli_warning(self):  # #192 reviewer F1, F2, F4, F7 + the 2 surviving mutants
        relay.CFG["threads"].update(effort_default="medium", effort_high_words=["budget"],
                                    models={"opus": "o[1m]", "sonnet": "s[1m]", "fable": "f[1m]"})
        relay.thread_dispatch(("new", "e", "x | model=sonnet | effort=high"), "x")  # effort alone lifts it
        relay.thread_dispatch(("new", "Trip budget", "x | model=sonnet | effort=medium"), "x")  # the word alone
        relay.thread_dispatch(("new", "rename", "rename files | effort=low"), "x")  # sonnet
        relay.thread_dispatch(("to", "3", "check it | effort=high"), "x")  # no model tag: still lifted at run time
        relay.thread_dispatch(("new", "draft", "x | model=sonnet | effort=medium"), "x")  # #407: sonnet at medium
        db = relay.threads_db()
        self.assertEqual([db[k]["model"] for k in "124"], ["opus", "opus", "sonnet"])
        relay.thread_dispatch(("new", "f", "x | model=sonnet | effort=xhigh"), "x")
        relay.thread_dispatch(("to", "4", "stuck | effort=xhigh"), "x")
        self.assertEqual(relay.threads_db()["5"]["model"], "opus")
        self.assertIn("effort=xhigh]", relay.thread_list().splitlines()[3])  # the coordinator sees it was tried
        relay.thread_dispatch(("to", "5", "go | model=fable | effort=high"), "x")
        relay.thread_dispatch(("to", "4", "solved | model=opus | effort=high"), "x")
        db = relay.threads_db()
        self.assertEqual([(db[k]["model"], db[k]["effort"]) for k in "54"], [("fable", "high"), ("opus", "high")])
        self.assertIn("effort=xhigh", relay.MODEL_RULES)
        self.assertIn("fable = only when the owner asks", relay.MODEL_RULES)
        with mock.patch.object(relay, "run_claude", return_value=R("ok\n@@STATE: review")) as rc:
            relay.thread_run("3", "go")
            args = rc.call_args[0][0]
            self.assertEqual(args[args.index("--model") + 1], "o[1m]")
        self.assertEqual(relay.take_model("set model=sonnet in the toml"), ("set model=sonnet in the toml", ""))
        self.assertEqual(relay.take_model("the old model=gpt4 was wrong | model=fable"),
                         ("the old model=gpt4 was wrong", "fable"))
        self.assertEqual(relay.take_model("fix | model=haiku"), ("fix", ""))  # unknown tag leaves the brief
        self.assertEqual(relay.take_model("Fix this:\nmodel=pick_model(x)\nthen test"),
                         ("Fix this:\nmodel=pick_model(x)\nthen test", ""))  # code stays (R2-2)
        line = "You've hit your Fable limit · resets 9:50pm (Europe/Amsterdam)"
        cmd = [sys.executable, "-c", f"import sys; print({line!r}); "
               "sys.stderr.write('[claude-code:unrecognized_model] {\"model\":\"f\"}\\n')"]
        with mock.patch.object(relay, "hold_if_stopping"):  # an earlier test may leave STOPPING set
            with self.assertRaises(relay.ClaudeLimit):  # exit 0 + the CLI warning on stderr: still a limit
                relay.run_claude(cmd, self.tmp.name, "")
            r = relay.run_claude([sys.executable, "-c", "import sys; sys.stderr.write('[claude-code:x] y\\n')"],
                                 self.tmp.name, "")
        self.assertEqual(r.stderr, "")  # the warning never becomes a report

    def test_models_off_and_checked(self):
        relay.thread_dispatch(("new", "a", "go | model=fable"), "x")  # no threads.models: nothing changes
        self.assertEqual(relay.threads_db()["1"]["model"], "")
        self.assertNotIn("model=", relay.owner_system(relay.CFG))
        with mock.patch.object(relay, "run_claude", return_value=R("ok\n@@STATE: review")) as rc:
            self.jobs[0][1]()
            self.assertNotIn("--model", rc.call_args[0][0])
        for bad in ({"haiku": "haiku"}, {"opus": "claude-haiku-5-5"}, {"opus": 5}, ["opus"], {"Fable": "f"}):
            cfg = dict(relay.CFG, threads=dict(relay.CFG["threads"], models=bad))
            self.assertTrue([e for e in relay.validate(cfg)[0] if "threads.models" in e], bad)
        cfg = dict(relay.CFG, threads=dict(relay.CFG["threads"], models={"sonnet": "sonnet"}))
        self.assertTrue([w for w in relay.validate(cfg)[1] if "[1m]" in w])

    def test_decisions_by_topic(self):
        relay.thread_dispatch(("new", "a", "plan | topic=budget"), "x")
        relay.thread_dispatch(("new", "b", "plan | topic=mom"), "x")
        self.assertIn("topic=budget", relay.thread_list())
        with mock.patch.object(relay, "run_claude",
                               return_value=R("Done.\n@@DECISION: no insulation\n@@DECISION [general]: Mac on power\n@@STATE: review")):
            self.jobs[0][1]()  # #1 budget
        self.assertNotIn("@@", relay.read(relay.st("threads/main.md")))  # markers never reach the timeline
        for i in range(50):  # lots of other news must not push it out
            relay.take_decisions("#2", f"@@DECISION: mom item {i}", "mom")
        relay.threads_db("3", title="c", state="working", sid="", last="", topic="budget")
        with mock.patch.object(relay, "run_claude", return_value=R("ok\n@@STATE: review")) as rc:
            relay.thread_run("3", "go")
            p = rc.call_args[0][2]
            self.assertIn("[budget]: no insulation", p)
            self.assertIn("[general]: Mac on power", p)
            self.assertNotIn("mom item", p.split("MAIN CHAT")[0])  # other topics stay out of DECISIONS
            relay.take_decisions("#1", "@@DECISION: Lara 1729", "budget")
            relay.thread_run("3", "again")  # running session: only what is new
            self.assertIn("Lara 1729", rc.call_args[0][2])
            self.assertNotIn("no insulation", rc.call_args[0][2].split("MAIN CHAT")[0])

    def test_routing(self):
        relay.threads_db("4", title="x", state="working", sid="", last="")
        self.assertFalse(relay.thread_route("m", "hello", None))  # coordinator
        self.assertFalse(relay.thread_route("m", "#9 no such thread", None))
        with mock.patch.object(relay, "quoted_text", lambda c, m: '[Replying to your message: "#4 x: hi"]\n'):
            self.assertTrue(relay.thread_route("m", "and then?", None))
        self.assertTrue(relay.thread_route("m", "/done 4", None))
        self.assertEqual(self.sent[-1], "Closed #4.")
        self.assertTrue(relay.thread_route("m", "/threads", None))
        self.assertEqual(self.sent[-1], "No open threads.")


if __name__ == "__main__":
    unittest.main()
