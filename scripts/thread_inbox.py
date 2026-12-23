#!/usr/bin/env python3
"""Claude Code hook for a relay run (#245, #425): hands the run what came in while it worked. A thread gets the
notes of the coordinator, so it never reports "waiting for X" after X arrived. The owner chat gets the owner's
newer messages, so a run is never killed for them.

The relay writes each queued note as <inbox>/<job key>.md (thread_job) and starts the run with
  PostToolUse -> thread_inbox.py <inbox> <tag>   new notes go in as extra context after the tool step
  Stop        -> thread_inbox.py <inbox> <tag>   new notes block the stop, so the run goes on with them
An owner run has a third argument, <until> (epoch seconds): at its end it only takes messages before that time. A
younger run answers all in one reply; an older one sends its answer first, and the message gets the next turn.
<tag> is the session's tag (relay.py note_tag); its system prompt trusts only a block with that tag (relay.py INBOX_RULE).
A note handed over here is renamed to <name>.taken; its queued job sees that and does not run it
again (relay.py inbox_take). Plain code, stdlib only, never fails the run: any error = no note."""
import json
import os
import re
import sys
import time

NAME = re.compile(r"(?:thread-[0-9]+|owner)-[0-9.]+\.md")  # only the relay's own note files (review F10)
STOP_TAIL = ("\n\n(Only your LAST message reaches the coordinator: after you act on this note, write your whole "
             "report again, with every @@ line and the @@STATE line.)")

HEAD = ("NEW NOTE FOR THIS THREAD [relay {tag}] (it came in while you worked; it is newer than your brief "
        "and any decision in it wins over your plan; act on it now, and do not report that you still wait "
        "for something this note already gives):")

OWNER_TAIL = ("\n\n(Only your LAST message goes out, and nothing of the answer you just wrote was sent: write one whole "
              "answer to everything, with every @@ line you still want.)")
OWNER_HEAD = ("NEW MESSAGE FROM THE OWNER [relay {tag}] (it came in while you work on this turn; the owner has read "
              "nothing of this turn yet. A correction or a stop in it wins: act on it before your next step. Answer "
              "everything in one reply):")


def take(inbox):
    """Rename each waiting note to .taken (atomic: a note is handed over once) and return the texts."""
    out = []
    for f in sorted(os.listdir(inbox)):
        if not NAME.fullmatch(f):
            continue
        p = os.path.join(inbox, f)
        try:
            os.rename(p, p + ".taken")
            with open(p + ".taken", encoding="utf-8") as fh:
                out.append(fh.read().strip())
        except OSError:
            continue
    return [x for x in out if x]


def main(argv, stdin):
    try:
        event = json.loads(stdin or "{}")
    except ValueError:
        event = {}
    name = event.get("hook_event_name", "")
    if len(argv) < 3 or not argv[2] or not os.path.isdir(argv[1]) or event.get("agent_id"):
        return ""  # no inbox, or a subagent's tool step: the main run gets the note itself
    until = float(argv[3]) if len(argv) > 3 else None
    if until is not None and name == "Stop" and time.time() >= until:
        return ""  # the answer is ready and the run is not young: it goes out first
    notes = take(argv[1])
    if not notes:
        return ""
    text = (HEAD if until is None else OWNER_HEAD).format(tag=argv[2]) + "\n\n" + "\n\n---\n\n".join(notes)
    if name == "Stop":
        return json.dumps({"decision": "block", "reason": text + (STOP_TAIL if until is None else OWNER_TAIL)})
    return json.dumps({"hookSpecificOutput": {"hookEventName": name or "PostToolUse", "additionalContext": text}})


if __name__ == "__main__":
    try:
        out = main(sys.argv, sys.stdin.read())
    except Exception:  # a hook error must never stop the run
        out = ""
    if out:
        print(out)
