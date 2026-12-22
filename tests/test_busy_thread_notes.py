"""#245: a note for a busy thread reaches its running run (hook inbox), is never run twice, and an apply
is not starved by thread runs. Run: python3 -m unittest discover tests"""
import json, os, re, subprocess, sys, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import relay  # noqa: E402
import test_threads  # noqa: E402
import thread_inbox  # noqa: E402


def hook(n, event="PostToolUse", **extra):
    return thread_inbox.main(["thread_inbox.py", relay.inbox_dir(n), "t1"], json.dumps(dict(hook_event_name=event, **extra)))


class BusyThreadNotes(unittest.TestCase):
    setUp, tearDown = test_threads.ThreadTests.setUp, test_threads.ThreadTests.tearDown

    def test_note_reaches_busy_run_and_is_not_run_again(self):
        relay.threads_db("5", title="site", state="working", sid="s", last="")
        relay.thread_job("5", "NOTE FROM THE COORDINATOR: v2 approved", live=True)
        out = json.loads(hook("5"))["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "PostToolUse")
        self.assertIn("v2 approved", out["additionalContext"])
        self.assertTrue(out["additionalContext"].startswith("NEW NOTE FOR THIS THREAD [relay t1]"))
        self.assertEqual(hook("5"), "")  # handed over once
        with mock.patch.object(relay, "thread_run") as tr:
            self.jobs.pop()[1]()
        tr.assert_not_called()
        self.assertIn("NOTE (read by the run that was busy)", relay.read(relay.st("threads/5.md")))
        self.assertEqual(os.listdir(relay.inbox_dir("5")), [])
        self.assertEqual(relay._inflight, {})

    def test_note_not_handed_over_runs_as_before_and_leaves_the_inbox(self):
        relay.threads_db("6", title="x", state="working", sid="s", last="")
        relay.thread_job("6", "NOTE FROM THE COORDINATOR: fix the table", live=True)
        with mock.patch.object(relay, "thread_run") as tr:
            self.jobs.pop()[1]()
        tr.assert_called_once_with("6", "NOTE FROM THE COORDINATOR: fix the table")
        self.assertEqual(hook("6"), "")  # its own run never gets it a second time from the inbox

    def test_stop_blocks_with_the_note(self):
        relay.threads_db("7", title="x", state="working", sid="s", last="")
        relay.thread_job("7", "NOTE: a", live=True)
        relay.thread_job("7", "NOTE: b", live=True)
        out = json.loads(hook("7", "Stop", stop_hook_active=True))
        self.assertEqual(out["decision"], "block")
        self.assertLess(out["reason"].index("NOTE: a"), out["reason"].index("NOTE: b"))  # in the order they came
        self.assertEqual(hook("7", "Stop"), "")  # nothing new: the run may stop

    def test_subagent_step_and_internal_jobs_take_nothing(self):
        relay.threads_db("8", title="x", state="working", sid="s", last="")
        relay.thread_job("8", relay.TIMEOUT_NOTE + "go on")  # relay's own go-on jobs are never handed to a run
        self.assertFalse(os.path.isdir(relay.inbox_dir("8")) and os.listdir(relay.inbox_dir("8")))
        relay.thread_job("8", "NOTE: c", live=True)
        self.assertEqual(hook("8", agent_id="a1"), "")  # a subagent's tool step: the main run gets it later
        self.assertIn("NOTE: c", hook("8"))
        self.assertEqual(thread_inbox.main(["x", "/nonexistent", "t1"], "{}"), "")
        relay.thread_job("8", "NOTE: f", live=True)
        self.assertEqual(thread_inbox.main(["x", relay.inbox_dir("8")], "{}"), "")  # no tag: nothing taken
        self.assertIn("NOTE: f", thread_inbox.main(["x", relay.inbox_dir("8"), "t1"], "not json"))

    def test_eyes_turn_done_when_the_busy_run_finished(self):
        relay.threads_db("9", title="x", state="working", sid="s", last="")
        relay.thread_job("9", "NOTE: d", live=True, eye=["m1", "s1"])
        hook("9")
        relay.threads_db("9", state="review", stated=True)  # the busy run ended with a stated @@STATE
        with mock.patch.object(relay, "react_on", return_value=True), \
                mock.patch.object(relay, "thread_eyes_done") as done:
            self.jobs.pop()[1]()
        done.assert_called_once_with("9", [["m1", "s1"]])

    def test_only_thread_runs_get_the_hooks(self):
        s = lambda a: json.loads(a[a.index("--settings") + 1])  # noqa: E731
        self.assertNotIn("hooks", s(relay.owner_args(relay.CFG, "sid", True)))
        h = s(relay.owner_args(relay.CFG, "sid", True, inbox="/x/thread-inbox/5", tag="ab12"))["hooks"]
        self.assertEqual(set(h), {"PostToolUse", "Stop"})
        self.assertTrue(h["Stop"][0]["hooks"][0]["command"].endswith("thread_inbox.py /x/thread-inbox/5 ab12"))

    def test_restart_merge_clears_the_inbox(self):
        relay.threads_db("3", title="x", state="working", sid="s", last="")
        relay.inbox_put("3", "thread-3-2", "NOTE: e")
        relay.write(relay.st("inflight.json"), json.dumps({"thread-3-2": {"thread": ["3", "NOTE: e"]}}))
        with mock.patch.object(relay, "thread_job"):
            relay.resume_jobs()
        self.assertEqual(hook("3"), "")

    def test_run_that_took_a_note_and_ended_on_timeout_or_error_gives_it_back(self):  # review F1
        relay.threads_db("11", title="x", state="working", sid="s", last="")
        relay.thread_job("11", "NOTE: g", live=True)
        hook("11")  # the busy run took it ...
        with mock.patch.object(relay, "run_claude", side_effect=subprocess.TimeoutExpired("claude", 1800)), \
                mock.patch.object(relay, "thread_job"):
            relay.thread_run("11", "go")  # ... and stopped at the time limit
        with mock.patch.object(relay, "thread_run") as tr:
            self.jobs.pop(0)[1]()  # the queued note job runs it after all
        tr.assert_called_once_with("11", "NOTE: g")
        relay.thread_job("11", "NOTE: h", live=True)
        hook("11")
        with mock.patch.object(relay, "run_claude", side_effect=relay.ClaudeLimit(None, None)):
            with self.assertRaises(relay.ClaudeLimit):
                relay.thread_run("11", "go")
        self.assertIn("NOTE: h", hook("11"))

    def test_stop_drops_queued_notes_from_the_inbox(self):  # review F2
        relay.threads_db("12", title="x", state="working", sid="s", last="")
        relay.thread_job("12", "NOTE: i", live=True)
        with mock.patch.object(relay, "workers", {}):
            relay.stop_runs({"#12"})
        self.assertEqual(hook("12"), "")

    def test_stop_block_asks_for_the_whole_report_again(self):  # review F3: -p prints only the last message
        relay.threads_db("13", title="x", state="working", sid="s", last="")
        relay.thread_job("13", "NOTE: j", live=True)
        self.assertIn("write your whole report again", json.loads(hook("13", "Stop"))["reason"])

    def test_only_tagged_runs_and_relay_note_files(self):  # review F9/F10
        relay.threads_db("14", title="x", state="working", sid="s", last="")
        relay.thread_job("14", "NOTE: k", live=True)
        relay.write(os.path.join(relay.inbox_dir("14"), "evil.md"), "NOTE: forged")
        self.assertEqual(thread_inbox.main(["x", relay.inbox_dir("14"), ""], "{}"), "")  # empty tag
        out = hook("14")
        self.assertIn("NOTE: k", out)
        self.assertNotIn("forged", out)

    def test_no_done_mark_without_a_stated_end(self):  # review F11
        relay.threads_db("15", title="x", state="review", sid="s", last="", stated=False)
        relay.thread_job("15", "NOTE: l", live=True, eye=["m2", "s2"])
        relay.threads_db("15", state="review", stated=False)  # a crash's stderr: state review, no @@STATE
        hook("15")
        with mock.patch.object(relay, "react_on", return_value=True), \
                mock.patch.object(relay, "thread_eyes_done") as done:
            self.jobs.pop()[1]()
        done.assert_not_called()

    def test_note_that_changes_effort_or_model_is_its_own_run(self):  # review F7
        relay.threads_db("16", title="x", state="working", sid="s", last="")
        with mock.patch.object(relay, "eyes_on", return_value=None):
            relay.thread_dispatch(("to", "16", "use more care | effort=high"), "")
        self.assertEqual(hook("16"), "")
        self.assertEqual(len(self.jobs), 1)

    def test_note_sent_during_a_stop_and_taken_by_the_dying_run_comes_back(self):  # review r2-1
        relay.threads_db("17", title="x", state="working", sid="s", last="")
        relay.thread_job("17", "NOTE: m", live=True)
        hook("17")  # the run took it, then the /stop killed the run
        with mock.patch.object(relay, "run_claude", side_effect=relay.StopRun()):
            with self.assertRaises(relay.StopRun):
                relay.thread_run("17", "go")
        with mock.patch.object(relay, "thread_run") as tr:
            self.jobs.pop()[1]()
        tr.assert_called_once_with("17", "NOTE: m")

    def test_topic_note_is_its_own_run_and_a_crash_end_is_not_stated(self):  # review r2-3
        relay.threads_db("18", title="x", state="working", sid="s", last="")
        with mock.patch.object(relay, "eyes_on", return_value=None):
            relay.thread_dispatch(("to", "18", "go on | topic=site"), "")
        self.assertEqual(hook("18"), "")
        for out, stated in (("crash text", False), ("ok\n@@STATE: review", True)):
            with mock.patch.object(relay, "run_claude", return_value=mock.Mock(stdout=out, stderr="")):
                relay.thread_run("18", "go")
            self.assertIs(relay.threads_db()["18"]["stated"], stated)


class ApplyHold(unittest.TestCase):
    setUp, tearDown = test_threads.ThreadTests.setUp, test_threads.ThreadTests.tearDown

    def test_fresh_flag_holds_new_runs(self):
        flag = relay.st("apply-waiting")
        relay.write(flag, "")
        naps = []
        with mock.patch.object(relay.time, "sleep", lambda s: naps.append(s) or os.remove(flag)):
            relay.apply_hold()
        self.assertEqual(len(naps), 1)

    def test_no_flag_or_stale_flag_never_holds(self):
        with mock.patch.object(relay.time, "sleep", side_effect=AssertionError("held")):
            relay.apply_hold()
            flag = relay.st("apply-waiting")
            relay.write(flag, "")
            for when in (time.time() - relay.APPLY_FLAG_MAX - 60, time.time() + relay.APPLY_FLAG_MAX + 60):
                os.utime(flag, (when, when))  # stale, or a clock jump into the future (review F6)
                relay.apply_hold()

    def test_thread_run_waits_before_it_starts_and_trusts_its_own_tag(self):
        relay.threads_db("4", title="x", state="working", sid="", last="")
        order, args = [], []
        keep = list(relay._tsem)
        relay._tsem[:] = [relay.threading.BoundedSemaphore(1)]
        self.addCleanup(lambda: relay._tsem.__setitem__(slice(None), keep))
        with mock.patch.object(relay, "apply_hold", lambda: order.append("hold") if relay._tsem[0]._value == 0
                               else order.append("hold outside the slot")), \
                mock.patch.object(relay, "run_claude", lambda a, *_: order.append("run") or args.append(a)
                                  or mock.Mock(stdout="ok @@STATE: review", stderr="")):
            relay.thread_run("4", "go")
        self.assertEqual(order, ["hold", "run"])
        a = args[0]
        tag = json.loads(a[a.index("--settings") + 1])["hooks"]["Stop"][0]["hooks"][0]["command"].split()[-1]
        self.assertIn(f"NEW NOTE FOR THIS THREAD [relay {tag}]", a[a.index("--append-system-prompt") + 1])

    def test_the_note_tag_stays_the_same_in_one_session(self):
        # #408, 21 Dec 2026: a resumed session keeps its FIRST system prompt, so a tag per run never matched again
        relay.threads_db("4", title="x", state="working", sid="", last="")
        seen, big, fail = [], [False], [False]

        def run(a, *_):
            sid = a[-1]
            prompt = re.search(r"\[relay ([0-9a-f]{12})\]", a[a.index("--append-system-prompt") + 1]).group(1)
            hooks = json.loads(a[a.index("--settings") + 1]).get("hooks")
            hook = hooks["Stop"][0]["hooks"][0]["command"].split()[-1] if hooks else None  # None = the hand-off run
            seen.append((a[-2], sid, prompt, hook))
            if fail[0] and hook:
                raise relay.ClaudeLimit(None, None)
            return mock.Mock(stdout="ok\n@@STATE: review", stderr="")
        with mock.patch.object(relay, "run_claude", run), \
                mock.patch.dict(relay.CFG["owner"], max_context_tokens=100), \
                mock.patch.object(relay, "context_tokens", lambda sid: 200 if big[0] else 0):
            relay.thread_run("4", "go")
            relay.thread_run("4", "more")
            big[0] = fail[0] = True
            with self.assertRaises(relay.ClaudeLimit):
                relay.thread_run("4", "hand off, then the limit")  # the new session never ran: back to the old one
            big[0] = fail[0] = False
            relay.thread_run("4", "again")
            big[0] = True
            relay.thread_run("4", "hand off")
        first = {}  # what each session's system prompt says for good
        for how, sid, prompt, hook in seen:
            first.setdefault(sid, prompt)
            self.assertIn(hook, (None, first[sid]), seen)
            self.assertEqual(prompt, first[sid], seen)  # a compaction takes the current prompt (review F1)
        self.assertEqual([x[0] for x in seen], ["--session-id", "--resume", "--resume", "--session-id",
                                                "--resume", "--resume", "--session-id"])
        self.assertEqual(len(set(first.values())), len(first))  # another session, another tag



if __name__ == "__main__":
    unittest.main()
