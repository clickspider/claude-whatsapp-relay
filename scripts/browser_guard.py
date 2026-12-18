#!/usr/bin/env python3
"""#386 hook guard for agents with browser = true (the owner's logged-in Comet).
argv: --state <file> <site> <site> ... (a host is allowed when it equals a site or ends with '.'+site).
PreToolUse:
- navigate / tabs_create_mcp with a url: only a plain http(s) URL on an allowed site (strict match: no
  backslash, user@host or spaces; review r2 P0), no back/forward.
- every tool that names a tabId (navigate, read, look, close): only a tab THIS agent created (state file,
  outside the agent's folders). Tabs other sessions opened (a logged-in mail tab) stay out of reach.
- computer: only looking actions (screenshot, zoom, scroll, scroll_to, wait); no click, type or key.
PostToolUse on tabs_create_mcp: remember the new tab id from the tool's answer.
Exit 2 = block (Claude Code shows stderr to the model). Any error = block (fail closed)."""
import json, re, sys

LOOK = {"screenshot", "zoom", "scroll", "scroll_to", "wait"}
URL_RE = re.compile(r"https?://((?:[a-z0-9-]+\.)+[a-z0-9-]+)(?::\d{1,5})?(?:[/?#][^\\\s]*)?", re.I)
TAB_RE = re.compile(r"tab\s*id\D{0,6}(\d{1,12})", re.I)


def site_ok(url, sites):
    m = URL_RE.fullmatch(str(url or "").strip())
    host = m.group(1).lower() if m else ""
    return bool(host) and any(host == s or host.endswith("." + s) for s in sites)


def load_tabs(state):
    try:
        with open(state) as f:
            return [str(t) for t in json.load(f)]
    except FileNotFoundError:
        return []


def save_tab(state, tab):
    tabs = [t for t in load_tabs(state) if t != tab] + [tab]
    with open(state, "w") as f:
        json.dump(tabs[-50:], f)  # newest 50, in the order they were made


def post(event, state):
    """PostToolUse: a tab this agent just created becomes its own."""
    if str(event.get("tool_name", "")).endswith("__tabs_create_mcp") and state:
        m = TAB_RE.search(json.dumps(event.get("tool_response"), ensure_ascii=False))
        if m:
            save_tab(state, m.group(1))
    return ""


def verdict(event, sites, state=None):
    """PreToolUse -> '' (allow) or the reason to block."""
    tool = str(event.get("tool_name", ""))
    inp = event.get("tool_input") or {}
    name = tool.rsplit("__", 1)[-1]
    if not tool.startswith("mcp__claude-in-chrome__"):
        return ""
    if "url" in inp or name == "navigate":
        url = str(inp.get("url", "")).strip()
        if url.lower() in ("back", "forward"):
            return "back/forward is blocked: navigate to a full URL on an allowed site"
        if not site_ok(url, sites):
            return f"blocked: only these sites may be opened in this browser: {', '.join(sites) or '(none)'}"
    if "tabId" in inp or name in ("navigate", "get_page_text", "read_page", "find", "computer", "tabs_close_mcp"):
        if not state or str(inp.get("tabId", "")) not in load_tabs(state):
            return "blocked: use only a tab you created yourself (tabs_create_mcp first)"
    if name == "computer" and str(inp.get("action", "")) not in LOOK:
        return f"blocked: '{inp.get('action', '')}' changes the page; only {', '.join(sorted(LOOK))} are allowed"
    return ""


def main():
    try:
        argv = sys.argv[1:]
        state = None
        if argv[:1] == ["--state"]:
            state, argv = argv[1], argv[2:]
        sites = [s.strip().lower().rstrip(".") for s in argv if s.strip()]
        event = json.load(sys.stdin)
        why = post(event, state) if event.get("hook_event_name") == "PostToolUse" else verdict(event, sites, state)
    except Exception as e:  # fail closed: a crash (exit 1) would let the tool run
        why = f"browser guard error, blocked: {e}"
    if why:
        print(why, file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException:
        sys.exit(2)
