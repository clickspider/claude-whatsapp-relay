#!/usr/bin/env python3
"""Claude Code hook for a relay thread run (#245): hands the run the notes that came in for its
thread while it worked, so it never reports "waiting for X" after X arrived.

The relay writes each queued note as <inbox>/<job key>.md (thread_job) and starts the run with
  PostToolUse -> thread_inbox.py <inbox> <tag>   new notes go in as extra context after the tool step
  Stop        -> thread_inbox.py <inbox> <tag>   new notes block the stop, so the run goes on with them
<tag> is the session's tag (relay.py note_tag); its system prompt trusts only a block with that tag (relay.py INBOX_RULE).
A note handed over here is renamed to <name>.taken; its queued job sees that and does not run it
again (relay.py inbox_take). Plain code, stdlib only, never fails the run: any error = no note."""
import json
import os
import re
import sys

NAME = re.compile(r"thread-[0-9]+-[0-9.]+\.md")  # only the relay's own note files (review F10)
STOP_TAIL = ("\n\n(Only your LAST message reaches the coordinator: after you act on this note, write your whole "
             "report again, with every @@ line and the @@STATE line.)")

HEAD = ("NEW NOTE FOR THIS THREAD [relay {tag}] (it came in while you worked; it is newer than your brief "
        "and any decision in it wins over your plan; act on it now, and do not report that you still wait "
        "for something this note already gives):")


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
    notes = take(argv[1])
    if not notes:
        return ""
    text = HEAD.format(tag=argv[2]) + "\n\n" + "\n\n---\n\n".join(notes)
    if name == "Stop":
        return json.dumps({"decision": "block", "reason": text + STOP_TAIL})
    return json.dumps({"hookSpecificOutput": {"hookEventName": name or "PostToolUse", "additionalContext": text}})


if __name__ == "__main__":
    try:
        out = main(sys.argv, sys.stdin.read())
    except Exception:  # a hook error must never stop the run
        out = ""
    if out:
        print(out)
