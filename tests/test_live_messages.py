"""#425: a message that comes in while an owner turn runs goes into that run (hook inbox). It stays in owner_buf until the
run ended well, so a stop, a timeout, the limit or a restart loses nothing and nothing is answered twice.
A stand-in `claude` runs the real hook script the way Claude Code does. Run: python3 -m unittest discover tests"""
import json, os, subprocess, sys, tempfile, time, unittest
from unittest import mock

sys.path[:0] = [os.path.join(os.path.dirname(__file__), ".."), os.path.dirname(__file__),
                os.path.join(os.path.dirname(__file__), "..", "scripts")]
import relay  # noqa: E402
import thread_inbox  # noqa: E402
from test_config import write_cfg  # noqa: E402

# plan.json, one entry per run: {"steps": n, "sleep": s, "rc": 0, "out": text or null, "end": sleep before the Stop hook}
FAKE = r'''#!%s
import json, os, subprocess, sys, time
d = os.path.dirname(os.path.abspath(__file__))
prompt = sys.stdin.read()
n = len([f for f in os.listdir(d) if f.startswith("run")])
plan = (json.load(open(d + "/plan.json")) + [{}] * 50)[n]
seen, args = [prompt], sys.argv
def save():
    json.dump({"seen": seen, "args": args}, open(d + "/tmp", "w")); os.replace(d + "/tmp", d + "/run%%03d" %% n)
save()
hooks = json.loads(args[args.index("--settings") + 1]).get("hooks", {})
def hook(name):
    out = ""
    for h in hooks.get(name, []):
        out = subprocess.run(h["hooks"][0]["command"], shell=True, input=json.dumps({"hook_event_name": name}), text=True, capture_output=True).stdout
    return json.loads(out) if out.strip() else {}
for _ in range(plan.get("steps", 1)):
    time.sleep(plan.get("sleep", 0.3))
    got = hook("PostToolUse")
    if got:
        seen.append(got["hookSpecificOutput"]["additionalContext"]); save()
while True:
    got = hook("Stop")
    if not got:
        break
    seen.append(got["reason"]); save()
time.sleep(plan.get("end", 0))
out = plan.get("out")
print(out if out is not None else "answer %%d" %% n)
sys.exit(plan.get("rc", 0))
''' % sys.executable


class Live(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cfg = relay.load_config(write_cfg(self.tmp.name, "[threads]\nenabled = true\n"))
        cfg["owner"].update(batch_seconds=0, new_session_hour=-1)
        cfg["feedback"].update(poll_seconds=-1)  # no lag window: a test message a moment after an answer is not early
        self.bin = os.path.join(self.tmp.name, "bin")
        os.makedirs(self.bin), os.makedirs(cfg["paths"]["state_dir"], exist_ok=True)
        cfg["paths"]["claude"] = os.path.join(self.bin, "claude")
        with open(cfg["paths"]["claude"], "w") as f:
            f.write(FAKE)
        os.chmod(cfg["paths"]["claude"], 0o755)
        self.plan()
        self.old = dict(relay.CFG), relay.OWNER
        relay.CFG.clear(), relay.CFG.update(cfg)
        relay.OWNER = cfg["owner"]["jid"]
        self.reset()
        self.sent, self.read, self.reacted = [], [], []
        self.p = [mock.patch.object(relay, "workers", {}),
                  mock.patch.object(relay, "allowed", lambda c: True),
                  mock.patch.object(relay, "send_text", lambda c, t, **k: self.sent.append(t)),
                  mock.patch.object(relay, "mark_read", lambda c, m: self.read.append(m)),
                  mock.patch.object(relay, "with_feedback", lambda c, m, s, fn: fn()),
                  mock.patch.object(relay, "api", lambda *a, **k: {}),
                  mock.patch.object(relay, "digest_soon", lambda: None)]
        for p in self.p:
            p.start()

    def reset(self):
        """What a new relay process starts with."""
        relay._inflight.clear(), relay._claimed.clear(), relay.LIMIT_RESUMED.clear(), relay.RESUMED.clear()
        relay.owner_buf.clear(), relay._owner_early.clear(), relay._prepped.clear(), relay._limit_noticed.clear()
        relay.owner_sched[0], relay._owner_sent[0] = False, 0.0
        relay._live.update(box="", put=[], n=0)

    def tearDown(self):
        self.idle()
        for p in self.p:
            p.stop()
        self.reset()
        relay.CFG.clear(), relay.CFG.update(self.old[0])
        relay.OWNER = self.old[1]
        self.tmp.cleanup()

    def plan(self, *runs):
        with open(os.path.join(self.bin, "plan.json"), "w") as f:
            json.dump(runs, f)

    def runs(self):
        out = []
        for f in sorted(os.listdir(self.bin)):
            if f.startswith("run"):
                with open(os.path.join(self.bin, f)) as fh:
                    out.append(json.load(fh))
        return out

    def until(self, what, seconds=10):
        end = time.time() + seconds
        while not what():
            self.assertLess(time.time(), end, f"never came: {self.sent} {[r['seen'] for r in self.runs()]}")
            time.sleep(0.01)

    def idle(self):
        q = lambda: relay.workers.get("owner")
        self.until(lambda: not (q() and (q().qsize() or relay.busy[0])))

    def say(self, mid, text, media=None):
        relay.route(mid, relay.OWNER, relay.OWNER, text, media)

    def started(self, n=1):
        self.until(lambda: len(self.runs()) >= n and relay._live["box"])

    def test_a_message_goes_into_the_running_turn_and_is_answered_once(self):
        self.plan({"steps": 3})
        self.say("m1", "book the hotel")
        self.started()
        self.say("m2", "no wait, the other one")
        self.until(lambda: self.sent)
        self.idle()
        run, = self.runs()  # one run, never killed, no second turn
        self.assertNotIn("other one", run["seen"][0])
        self.assertTrue(run["seen"][1].startswith("NEW MESSAGE FROM THE OWNER [relay " + relay.note_tag(relay.read(relay.st("session-id")))))
        self.assertRegex(run["seen"][1], r"#2 \(came in \d\d:\d\d, while you worked\) no wait, the other one")
        self.assertEqual(sum("other one" in s for s in run["seen"]), 1)
        self.assertEqual(self.sent, ["answer 0"])
        self.assertEqual((relay._inflight, relay.owner_buf, relay._claimed), ({}, [], set()))
        self.assertEqual(self.read, ["m2"])
        log = relay.read(relay.st("threads/main.md"))
        self.assertIn("book the hotel", log)
        self.assertEqual(log.count("no wait, the other one"), 1)

    def test_a_young_turn_takes_it_at_the_end_an_older_one_answers_first(self):
        self.plan({"steps": 0})
        real = relay.live_open

        def late(*a):  # the message is there when the run ends, before any tool step
            box = real(*a)
            self.say("m2", "and tea") if not self.runs() else None
            self.until(lambda: relay._live["put"] or self.runs())
            return box
        for join, turns in ((15, 1), (0, 2)):
            with self.subTest(join=join), mock.patch.object(relay, "live_open", late):
                for f in os.listdir(self.bin):
                    if f.startswith("run"):
                        os.remove(os.path.join(self.bin, f))
                self.sent.clear()
                relay.CFG["owner"]["join_seconds"] = join
                self.say("m1", "coffee")
                self.until(lambda: len(self.sent) == turns)
                self.idle()
                runs = self.runs()
                self.assertEqual(len(runs), turns)
                self.assertIn("and tea", runs[-1]["seen"][-1])
                if turns == 1:
                    self.assertIn("nothing of the answer you just wrote was sent", runs[0]["seen"][-1])
                else:
                    self.assertTrue(runs[1]["seen"][0].startswith("(This message came in before your last answer"))

    def test_a_vote_a_reaction_and_a_command_wait_for_their_own_turn_and_keep_the_order(self):
        for i, (first, media) in enumerate((('ANSWER to "Send it?": Yes', None), ("👍", "reaction"), ("/new", None))):
            with self.subTest(first=first):
                n = len(self.runs())
                self.plan(*[{}] * n, {"steps": 2})
                self.say(f"a{i}", "work")
                self.started(n + 1)
                relay.owner_add(f"b{i}", first, media)
                self.say(f"c{i}", "after it")
                self.until(lambda: any("after it" in r["seen"][0] for r in self.runs()[n:]))
                self.idle()
                self.assertEqual(len(self.runs()[n]["seen"]), 1)  # neither went in, "after it" did not overtake
        self.assertEqual(relay._inflight, {})

    def test_stop_ends_the_run_and_drops_what_it_took_in(self):
        self.plan({"steps": 40, "sleep": 0.1})
        self.say("m1", "long work")
        self.started()
        self.say("m2", "more")
        self.until(lambda: len(self.runs()[0]["seen"]) == 2)
        relay.stop_runs(["owner"])
        self.idle()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("Stopped this chat: 1 running", self.sent[0])
        self.assertEqual((relay._inflight, relay.owner_buf, relay._live["box"], relay._prepped), ({}, [], "", {}))
        self.say("m3", "new work")  # after the stop: answered, and nothing of the old comes back
        self.until(lambda: len(self.sent) == 2)
        self.idle()
        self.assertEqual(len(self.runs()), 2)
        self.assertNotIn("more", "".join(self.runs()[1]["seen"]).split("SAYS:")[-1])

    def test_a_run_that_fails_keeps_the_message_for_the_next_turn(self):
        limit = "You've hit your session limit · resets 9:50pm (Europe/Amsterdam)"
        for i, bad in enumerate(({"rc": 1, "out": "boom"}, {"out": ""}, {"rc": 1, "out": limit}, {"end": 5})):
            with self.subTest(bad=bad):
                self.sent.clear()
                n = len(self.runs())
                self.plan(*[{}] * n, {"steps": 2, **bad})
                relay.CFG["limits"]["run_timeout_seconds"] = 2 if "end" in bad else 60
                self.say(f"a{i}", "work")
                self.started(n + 1)
                self.say(f"b{i}", "and more")
                self.until(lambda: len(self.runs()) == n + 2)
                self.idle()
                runs = self.runs()
                self.assertIn("and more", runs[n]["seen"][1])  # taken in, but that answer never came
                self.assertIn("and more", runs[n + 1]["seen"][0])
                self.assertIn(relay.RETAKE_NOTE, runs[n + 1]["seen"][0])  # it may have acted on it already (review N1)
                self.assertEqual(self.sent[-1], f"answer {n + 1}")
                self.assertNotIn(f"b{i}", relay._inflight)

    def test_a_restart_during_the_run_answers_both_once(self):
        self.plan({"steps": 2})
        self.say("m1", "work")
        self.started()
        self.say("m2", "and more")
        self.until(lambda: len(self.runs()[0]["seen"]) == 2)
        disk = relay.read(relay.st("inflight.json"))  # what the next process finds
        self.assertEqual(sorted(json.loads(disk)), ["m1", "m2"])
        self.until(lambda: self.sent)
        self.idle()
        self.sent.clear(), self.reset()
        relay.write(relay.st("inflight.json"), disk)
        relay.resume_jobs()
        self.until(lambda: self.sent)
        self.idle()
        prompts = "".join(s for r in self.runs()[1:] for s in r["seen"])
        self.assertEqual((prompts.count("and more"), relay._inflight), (1, {}))

    def test_both_are_marked_as_sending_before_the_answer_goes_out(self):
        self.plan({"steps": 2})
        seen = []
        relay.send_text = lambda c, t, **k: (seen.append(json.loads(relay.read(relay.st("inflight.json")))), self.sent.append(t))
        self.say("m1", "work")
        self.started()
        self.say("m2", "and more")
        self.until(lambda: self.sent)
        self.idle()
        self.assertEqual({k: bool(v.get("sending")) for k, v in seen[0].items()}, {"m1": True, "m2": True})

    def test_a_thread_brief_carries_the_joined_message(self):
        self.plan({"steps": 2, "out": "ok\n@@THREAD: hotel | book it"})
        with mock.patch.object(relay, "thread_dispatch", return_value="") as td:
            self.say("m1", "book the hotel")
            self.started()
            self.say("m2", "for two nights")
            self.until(lambda: td.called)
            self.idle()
        self.assertIn("for two nights", td.call_args[0][1])

    def test_an_unreadable_message_waits_for_its_own_turn(self):
        self.plan({"steps": 2})
        self.say("m1", "work")
        self.started()
        with mock.patch.object(relay, "owner_prep", lambda m, t, mt: (f"[a voice note {relay.UNREAD}]", True)):
            self.say("m2", None, "audio")
            self.until(lambda: len(self.runs()) == 2)
            self.idle()
        self.assertEqual(len(self.runs()[0]["seen"]), 1)
        self.assertIn(relay.UNREAD, self.runs()[1]["seen"][0])

    def test_a_voice_note_is_written_out_once(self):
        self.plan({"steps": 1, "end": 1.0})
        calls = []
        real = relay.owner_prep
        with mock.patch.object(relay, "owner_prep", lambda m, t, mt: calls.append(m) or real(m, t, mt)):
            self.say("m1", "work")
            self.until(lambda: self.runs() and not relay._live["put"] and "m1" in calls)
            time.sleep(0.8)  # past the last hook: this one waits for the next turn
            self.say("m2", "late one")
            self.until(lambda: len(self.sent) == 2)
            self.idle()
        self.assertEqual(calls, ["m1", "m2"])
        self.assertIn("late one", self.runs()[1]["seen"][0])

    def test_a_message_from_just_before_the_last_answer_says_so(self):
        relay.CFG["feedback"]["poll_seconds"] = 30
        self.plan({"steps": 2})
        self.say("m1", "work")
        self.started()
        relay._owner_sent[0] = time.time()
        self.say("m2", "yes")
        self.until(lambda: self.sent)
        self.idle()
        self.assertIn("(#2 came in before your last answer reached", self.runs()[0]["seen"][1])
        self.assertNotIn("came in before your last", relay.read(relay.st("threads/main.md")))  # not his words (review N3)

    def test_handoff_and_digest_runs_get_no_inbox_and_a_message_cuts_a_digest(self):
        got, rules = [], {}
        relay._wk.joined = []

        def run(args, cwd, prompt):
            rules.setdefault(args[-1], set()).add(args[args.index("--append-system-prompt") + 1])
            got.append((prompt.split(":")[0], "hooks" in json.loads(args[args.index("--settings") + 1]), relay._wk.preempt, relay._live["box"]))
            return subprocess.CompletedProcess(args, 0, "ok", "")
        relay._wk.preempt = relay._wk.live = False
        with mock.patch.object(relay, "run_claude", run):
            relay.ask_owner_claude("DIGEST: x")
            relay.rotate_session(relay.read(relay.st("session-id")), "test")
            relay.write(relay.st("session-id"), "s2")
            relay.claude_owner("LIVE: x", "s2", False, True), relay.claude_owner("DIGEST: x", "s2", False)
        self.assertEqual(got[:2], [("DIGEST", False, True, ""), ("HANDOFF", False, False, "")])
        self.assertTrue(got[2][1])
        self.assertEqual([len(x) for x in rules.values()], [1, 1])  # one text per session: another one costs a full rewrite of the prompt cache

    def test_the_prompt_is_fresh_in_owner_and_agent_runs(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = relay.load_config(write_cfg(d, '[[agent]]\nname = "alex"\njid = "31600000001@s.whatsapp.net"\n'))
            a = relay.agent_args(cfg, relay.agents(cfg)[0], "sid", False)
        self.assertEqual(a[a.index("--system-prompt-snapshot") + 1], "off")
        self.assertEqual(a[-2:], ["--resume", "sid"])  # agent runs without a session cut these two off
        a = relay.owner_args(relay.CFG, "sid", False)
        self.assertEqual(a[a.index("--system-prompt-snapshot") + 1], "off")
        self.plan({"steps": 0})
        self.say("m1", "hi")
        self.until(lambda: self.sent)
        args = self.runs()[0]["args"]
        self.assertEqual(args[args.index("--system-prompt-snapshot") + 1], "off")
        self.assertIn("NEW MESSAGES DURING YOUR TURN", args[args.index("--append-system-prompt") + 1])

    def test_a_message_from_between_the_batch_and_the_run_goes_in(self):
        self.plan({"steps": 2})
        real = relay.live_open

        def between(*a):
            if not self.runs():
                self.say("m2", "and tea")
            return real(*a)
        with mock.patch.object(relay, "live_open", between):
            self.say("m1", "coffee")
            self.until(lambda: self.sent)
            self.idle()
        self.assertEqual((len(self.runs()), len(self.sent)), (1, 1))
        self.assertIn("and tea", self.runs()[0]["seen"][1])

    def test_a_slow_voice_note_that_got_its_own_turn_does_not_go_in_as_well(self):
        self.plan({"steps": 1, "sleep": 0.6}, {"steps": 8})
        real, slow = relay.owner_prep, [1.5]

        def prep(m, t, mt):
            if m == "m2" and slow:
                time.sleep(slow.pop())
            return real(m, t, mt)
        with mock.patch.object(relay, "owner_prep", prep):
            self.say("m1", "work")
            self.started()
            self.say("m2", "spoken words")
            self.until(lambda: len(self.sent) == 2)
            self.idle()
        self.assertEqual(sum("spoken words" in s for r in self.runs() for s in r["seen"]), 1)

    def test_a_long_message_waits_for_its_own_turn(self):  # review N2: a long hook text comes through as a preview
        self.plan({"steps": 3})
        self.say("m1", "work")
        self.started()
        self.say("m2", "a" * 5000)
        self.say("m3", "b" * 5000)
        self.until(lambda: len(self.sent) == 2)
        self.idle()
        text = ["".join(r["seen"]) for r in self.runs()]
        self.assertTrue("a" * 5000 in text[0] or "a" * 5000 in text[1])
        self.assertEqual(sum(t.count("b" * 5000) for t in text), 1)
        self.assertTrue(all(len(s) < 9000 for s in self.runs()[0]["seen"]))
        self.sent.clear()
        self.plan({}, {}, {"steps": 3})
        self.say("m4", "work")
        self.started(3)
        self.say("m5", "c" * 9000)
        self.until(lambda: len(self.sent) == 2)
        self.idle()
        self.assertEqual(len(self.runs()[2]["seen"]), 1)
        self.assertIn("c" * 9000, self.runs()[3]["seen"][0])

    def test_each_run_has_its_own_inbox(self):  # review N4: a run that outlived its relay never takes a new message
        a, b = relay.live_open(), relay.live_open()
        relay.live_close(False)
        self.assertNotEqual(a, b)
        self.assertFalse(os.path.exists(a))
        self.assertTrue(os.path.isdir(b))

    def test_a_joined_voice_note_gets_a_voice_answer_and_the_reaction(self):
        self.plan({"steps": 3, "out": "ok\n@@REACT: 👍"})
        relay.CFG["owner"]["voice_replies"] = True
        spoken, slot = [], {}

        def feedback(c, m, s, fn):
            relay._react.slot = slot
            slot.update(chat=c, msg_id=m, sender=s, done=False)
            try:
                fn()
            finally:
                relay._react.slot = None
        real = relay.owner_prep
        with mock.patch.object(relay, "send_voice", lambda c, t: spoken.append(t)), mock.patch.object(relay, "with_feedback", feedback), \
                mock.patch.object(relay, "owner_prep", lambda m, t, mt: (real(m, t, mt)[0], m == "m2")):
            self.say("m1", "work")
            self.started()
            self.say("m2", "spoken")
            self.until(lambda: spoken)
            self.idle()
        self.assertEqual((spoken, slot["msg_id"]), (["ok"], "m2"))

    def test_on_live_message_gets_the_words_of_a_joined_message(self):
        hook, out = relay.st("on_live_message"), os.path.join(self.tmp.name, "got")
        with open(hook, "w") as f:
            f.write(f"#!/bin/sh\ncat > '{out}'\n")
        os.chmod(hook, 0o755)
        self.plan({"steps": 2})
        self.say("m1", "work")
        self.started()
        self.say("m2", "log this")
        self.until(lambda: self.sent)
        got = json.loads(relay.read(out))
        self.assertIn("log this", got["prompt"])
        self.assertIn("SAYS:", got["prompt"])
        self.assertEqual(got["cwd"], relay.CFG["owner"]["folder"])

    def test_many_messages_none_lost_none_twice(self):
        self.plan(*[{"steps": 2, "sleep": 0.05}] * 50)
        for i in range(40):
            self.say(f"m{i}", f"<word{i}>")
            time.sleep(0.03 * (i % 4))
        self.until(lambda: not relay._inflight, 30)
        self.idle()
        words = "".join(s.split("SAYS:")[-1] for r in self.runs() for s in r["seen"])
        for i in range(40):
            self.assertEqual(words.count(f"<word{i}>"), 1, i)
        self.assertEqual(len(self.sent), len(self.runs()))
        self.assertLess(len(self.runs()), 40)


class EarlyMark(Live):
    """#424 review N1: an old "yes" never becomes the answer to a question that goes out now, also over a restart."""
    for _n in [n for n in dir(Live) if n.startswith("test_")]:
        locals()[_n] = None

    def test_a_waiting_message_is_marked_on_disk_before_the_answer_and_its_tail(self):
        got = []
        disk = lambda *a, **k: got.append(json.loads(relay.read(relay.st("inflight.json")))["old"].get("early"))
        relay.inflight("old", {"route": ["old", relay.OWNER, relay.OWNER, "yes", None]})
        relay.owner_buf.append(("old", "yes", None, time.time()))
        time.sleep(0.01)
        relay.CFG["feedback"]["poll_seconds"] = 2
        with mock.patch.object(relay, "send_text", disk), mock.patch.object(relay, "send_tail", disk), \
                mock.patch.object(relay, "mail_gate_ask", lambda: None):
            relay.coordinator_send("Shall I cancel the hotel?\n@@FILE: x.pdf", "hi")
            self.assertEqual(got, [True, True])
            got.clear(), relay._owner_early.clear()
            relay.inflight("old", {"route": ["old", relay.OWNER, relay.OWNER, "yes", None]})
            relay.coordinator_send("@@DRAFT\nDear hotel\n@@END", "hi")
        self.assertEqual(got[0], True)

    def test_a_message_that_came_during_the_send_is_marked_before_the_tail(self):
        got = []
        relay.CFG["feedback"]["poll_seconds"] = 2

        def send(*a, **k):  # a voice answer takes seconds
            relay.inflight("old", {"route": ["old", relay.OWNER, relay.OWNER, "yes", None]})
            relay.owner_buf.append(("old", "yes", None, time.time()))
        with mock.patch.object(relay, "send_text", send), mock.patch.object(relay, "mail_gate_ask", lambda: None), \
                mock.patch.object(relay, "send_tail", lambda *a, **k: got.append(relay._inflight["old"].get("early"))):
            relay.coordinator_send("Shall I cancel the hotel?", "hi")
        self.assertEqual(got, [True])

    def test_route_keeps_the_mark_for_a_second_restart(self):
        relay._owner_early.add("old")
        with mock.patch.object(relay, "enqueue", lambda k, fn: None):
            self.say("old", "yes")
            self.say("new", "hello")
        rec = json.loads(relay.read(relay.st("inflight.json")))
        self.assertEqual((rec["old"].get("early"), rec["new"].get("early")), (True, None))
        relay.owner_buf.clear(), relay._inflight.clear()

    def test_the_wait_for_more_messages_already_has_the_mark_on_disk(self):
        got = []
        relay._owner_sent[0] = time.time()
        relay.CFG["feedback"]["poll_seconds"] = 2
        relay.inflight("old", {"route": ["old", relay.OWNER, relay.OWNER, "yes", None]})
        relay.owner_buf.append(("old", "yes", None, time.time() - 1))
        relay.CFG["owner"]["batch_seconds"] = 1.2
        with mock.patch.object(relay.time, "sleep", lambda s: got.append(json.loads(relay.read(relay.st("inflight.json")))["old"].get("early"))), \
                mock.patch.object(relay, "limit_guard", lambda *a: None):
            relay.owner_drain()
        self.assertTrue(got and all(got))


class Version(unittest.TestCase):
    def test_check_names_a_claude_without_the_fresh_prompt_flag(self):
        for out, want in (("2.1.256 (Claude Code)", "2.1.256"), ("2.1.257 (Claude Code)", ""), ("2.2.0", ""), ("?", "")):
            with mock.patch.object(relay.subprocess, "run", return_value=mock.Mock(stdout=out)):
                self.assertEqual(relay.claude_too_old("claude"), want)


class OwnerHook(unittest.TestCase):
    def test_the_script_takes_owner_files_and_keeps_the_thread_text(self):
        with tempfile.TemporaryDirectory() as d:
            def put(name):
                with open(os.path.join(d, name), "w") as f:
                    f.write("hello")
            call = lambda ev, *until: thread_inbox.main(["x", d, "t1", *until], json.dumps({"hook_event_name": ev}))
            put("owner-1.md"), put("other.md")
            self.assertEqual(call("Stop", "1"), "")  # past `until`: the answer goes out first
            self.assertIn("NEW MESSAGE FROM THE OWNER [relay t1]", json.loads(call("PostToolUse", "1"))["hookSpecificOutput"]["additionalContext"])
            put("owner-2.md")
            self.assertEqual(json.loads(call("Stop", str(time.time() + 9)))["decision"], "block")
            put("thread-5-1.2.md")
            self.assertIn("NEW NOTE FOR THIS THREAD [relay t1]", json.loads(call("Stop"))["reason"])
            self.assertTrue(os.path.exists(os.path.join(d, "other.md")))


if __name__ == "__main__":
    unittest.main()
