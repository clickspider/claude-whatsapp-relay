#!/usr/bin/env python3
"""Tell the owner on WhatsApp when the relay is down. Plain code, no AI, no import of relay.py
(a broken relay.py is exactly the case it must survive).

launchd runs it every minute (launchd/watchdog.plist.template). The relay touches <state>/heartbeat
about every 20 s. When the heartbeat is older than 2 minutes for [watchdog] down_minutes in a row
(a crash loop, a hang, a job that is gone), it first restarts the relay itself (launchctl kickstart -k,
max KICKS_PER_HOUR) and waits WAIT_AFTER_KICK for a fresh heartbeat: back = one log line, no message
(the owner, 6 Nov 2026: no spam, fix it yourself). Still down = ONE message straight through the bridge,
and <state>/watchdog-down.json; one more restart RETRY_AFTER later, without a second message. The relay
itself says "back" after its next start (only when that file exists, so only after a message) and removes
that file. Asleep (a gap between two ticks) = no alarm; owner.night (or watchdog.night) = wait for the morning.

Optional dead man's switch, for what this job cannot tell you itself (the Mac, the internet, the bridge or this job
is dead): put the ping address of an outside timer (for example Healthchecks.io) in PING_FILE, chmod 600. Every tick
then sends it one empty GET, only while the relay beats AND the bridge is connected to WhatsApp. When the pings stop,
that service tells you by mail or push. No file = off. The address is a secret: it is never printed.
Usage: relay_watchdog.py --config path/to/relay.config.toml"""
import datetime, http.client, json, os, signal, sqlite3, subprocess, sys, time, tomllib, urllib.error, urllib.request
from zoneinfo import ZoneInfo

STALE = 120  # seconds without a heartbeat before the watchdog starts counting
WAIT_AFTER_KICK = 120  # a restart gets this long to touch the heartbeat before the owner hears of it
RETRY_AFTER = 600  # after the message: one more restart this much later, no second message
KICKS_PER_HOUR = 3  # then it only waits (and tells the owner once)
GAP = 180    # a gap this long between two ticks = the Mac slept: start counting again
PING_FILE = "~/.config/claude-whatsapp-relay/ping-url"  # the outside timer's address; no file = no pings


def path(p, base):
    p = os.path.expanduser(p)
    return p if os.path.isabs(p) else os.path.normpath(os.path.join(base, p))


def settings(conf):
    with open(conf, "rb") as f:
        raw = tomllib.load(f)
    base = os.path.dirname(os.path.abspath(conf))
    o, b, w = raw.get("owner", {}), raw.get("bridge", {}), raw.get("watchdog", {})
    return {"state": path(raw.get("paths", {}).get("state_dir", "state"), base),
            "store": path(b.get("store", ""), base), "api": b.get("api", "http://127.0.0.1:8080/api"),
            "owner": o.get("jid", ""), "tz": o.get("timezone", "UTC"), "night": w.get("night", o.get("night", [])),
            "label": raw.get("launchd", {}).get("label", ""), "enabled": w.get("enabled", True), "minutes": w.get("down_minutes", 3),
            "text": w.get("down_text", "The relay is down since {since} and does not answer. Log: {log}"),
            "log": path(raw.get("launchd", {}).get("log_dir", "~/Library/Logs/claude-whatsapp-relay"), base)}


def at_night(s, now):
    n = s["night"]
    if not n:
        return False
    h = datetime.datetime.fromtimestamp(now, ZoneInfo(s["tz"])).hour
    return (n[0] <= h or h < n[1]) if n[0] > n[1] else n[0] <= h < n[1]


def token(s):
    tok = os.environ.get("WHATSAPP_BRIDGE_TOKEN", "").strip()
    if not tok:
        with open(os.path.join(s["store"], ".bridge-token")) as f:
            tok = f.read().strip()
    return tok


def send(s, text):
    """Through the bridge API; returns the message id from the bridge store (the relay skips that row)."""
    tok = token(s)
    req = urllib.request.Request(f"{s['api']}/send", json.dumps({"recipient": s["owner"], "message": text}).encode(),
                                 {"Content-Type": "application/json", "Authorization": "Bearer " + tok})
    urllib.request.urlopen(req, timeout=30).read()
    try:
        c = sqlite3.connect(f"file:{os.path.join(s['store'], 'messages.db')}?mode=ro", uri=True)
        row = c.execute("SELECT id FROM messages WHERE chat_jid = ? AND is_from_me AND content = ? "
                        "ORDER BY rowid DESC LIMIT 1", (s["owner"], text)).fetchone()
        c.close()
        return row[0] if row else ""
    except sqlite3.Error:
        return ""


def kick(s):
    """Restart the relay job (-k: also a hung one). From this separate process, never from the relay."""
    subprocess.run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{s['label']}"], capture_output=True,
                   timeout=30, check=True)


def tick(s, now=None, sender=send, kicker=kick):
    """One check. Returns what happened (for the log and the test)."""
    now = now or time.time()
    st = os.path.join(s["state"], "watchdog.json")
    down = os.path.join(s["state"], "watchdog-down.json")
    try:
        with open(st) as f:
            mem = json.load(f)
    except (OSError, ValueError):
        mem = {}
    hb = os.path.join(s["state"], "heartbeat")
    # fail closed: no heartbeat file (never written, or gone) ages from the last beat seen, else from now
    beat = os.path.getmtime(hb) if os.path.exists(hb) else mem.get("beat", now)
    since = mem.get("stale_since")
    if now - mem.get("last_tick", 0) > GAP or now - beat < STALE:
        since = None
    elif since is None:
        since = now
    what = "ok" if since is None else "stale"
    kicks = [k for k in mem.get("kicks", []) if now - k < 3600]
    last_kick = kicks[-1] if kicks else 0
    retried = mem.get("retried", False) and since is not None
    if since is None and mem.get("stale_since") and last_kick >= mem["stale_since"]:
        what = "healed"  # a restart of ours brought it back: log only
    def restart():
        if not s["label"]:  # no relay job to restart (or a test): straight to the message
            return False
        try:
            kicker(s)
            kicks.append(now)
            return True
        except Exception as e:  # launchctl missing or refused: tell the owner like before
            print(f"{time.strftime('%H:%M')} watchdog: restart failed: {e}", flush=True)
            return False
    if since is not None and now - since >= s["minutes"] * 60 and os.path.exists(down):
        if not retried and now - last_kick >= RETRY_AFTER and len(kicks) < KICKS_PER_HOUR and restart():
            retried, what = True, "retry"  # one more try after the message, no second message
    elif since is not None and now - since >= s["minutes"] * 60:
        if last_kick < since and len(kicks) < KICKS_PER_HOUR and restart():
            what = "restarted"
        elif last_kick >= since and now - last_kick < WAIT_AFTER_KICK:
            what = "waiting"
        elif at_night(s, now):
            what = "night"
        else:
            t = datetime.datetime.fromtimestamp(beat, ZoneInfo(s["tz"])).strftime("%H:%M")
            text = s["text"].format(since=t, log=os.path.join(s["log"], "relay.log"))
            try:
                mid, what = sender(s, text), "alerted"
            except urllib.error.URLError as e:  # never reached the bridge, or the bridge said "not sent": again next tick
                mid, what = None, f"alert failed: {e}"
            except (TimeoutError, ConnectionError, http.client.HTTPException):  # after the request went out: the
                mid, what = "", "alerted (outcome unknown)"  # bridge may have sent it, never a second message
            except Exception as e:  # not sent (no token): no down file, try again next tick
                mid, what = None, f"alert failed: {e}"
            if mid is not None:
                with open(down, "w") as f:
                    json.dump({"since": beat, "at": now, "id": mid, "text": text}, f)
    with open(st, "w") as f:
        json.dump({"last_tick": now, "stale_since": since, "kicks": kicks, "retried": retried, "beat": beat}, f)
    return what


def alive(s, tok, now=None):
    """The relay beats AND the bridge says it is connected to WhatsApp; any doubt = False = no ping.
    Not tick() == "ok": after a sleep that is also "ok" while the heartbeat is still old."""
    try:
        if abs((now or time.time()) - os.path.getmtime(os.path.join(s["state"], "heartbeat"))) >= STALE:
            return False
        req = urllib.request.Request(f"{s['api']}/health", headers={"Authorization": "Bearer " + tok})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.load(r).get("connected") is True
    except Exception:  # no heartbeat, bridge gone, 503 = disconnected, odd answer
        return False


def ping(file=PING_FILE):
    """One empty GET to the outside timer. Returns "" (sent, or not set up) or what went wrong, never the address."""
    try:
        with open(os.path.expanduser(file)) as f:
            url = f.read().strip()
    except FileNotFoundError:
        return ""
    except (OSError, ValueError) as e:
        return f"cannot read the ping file ({type(e).__name__})"
    if not url.startswith("https://") or len(url.split()) != 1:
        return "the ping file does not hold one https address"
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            # Healthchecks.io answers 200 "OK (not found)" to an address it does not know
            return "the timer does not know this address" if b"not found" in r.read(200) else ""
    except urllib.error.HTTPError as e:
        return f"HTTP {e.code}"
    except Exception as e:  # the error text can hold the address: only its type
        return type(e).__name__


def main(argv):
    conf = argv[argv.index("--config") + 1] if "--config" in argv else "relay.config.toml"
    s = settings(conf)
    if not s["enabled"] or not s["owner"]:
        return 0
    tok = ""
    try:
        tok = token(s)  # every tick, so a token this job cannot read shows in the log before an outage needs it
    except OSError as e:
        print(f"{time.strftime('%H:%M')} watchdog: cannot read the bridge token: {e}", flush=True)
    what = tick(s)
    if what != "ok":  # "restarted", "healed" and "retry" only here in the log, never on WhatsApp
        print(f"{time.strftime('%H:%M')} watchdog: {what}", flush=True)
    signal.alarm(30)  # urlopen's timeout is per read: a hanging answer ends this job, never blocks the next tick
    bad = ping() if alive(s, tok) else ""
    signal.alarm(0)
    if bad:
        print(f"{time.strftime('%H:%M')} watchdog: ping not sent: {bad}", flush=True)
    return 0


def demo():
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        s = {"state": d, "night": [], "tz": "UTC", "minutes": 3, "text": "down since {since}", "log": d, "label": ""}
        sent = []
        assert tick(s, 1000, None) == "ok"                  # no heartbeat file yet: the clock starts now
        nohb = lambda s, text: sent.append(text) or "MID0"  # noqa: E731
        for t in range(1060, 1500, 60):
            tick(s, t, nohb)
        assert len(sent) == 1, "a heartbeat that never comes is down, not fine"
        sent.clear()
        os.remove(os.path.join(d, "watchdog-down.json"))
        os.remove(os.path.join(d, "watchdog.json"))
        fake = lambda s, text: sent.append(text) or "MID1"  # noqa: E731
        hb = os.path.join(d, "heartbeat")
        open(hb, "w").close()
        t0 = os.path.getmtime(hb)
        assert tick(s, t0 + 30, fake) == "ok"
        assert tick(s, t0 + 150, fake) == "stale"          # stale, the count starts
        assert tick(s, t0 + 300, fake) == "stale"          # 2.5 min: not yet
        assert tick(s, t0 + 340, fake) == "alerted" and len(sent) == 1
        assert tick(s, t0 + 400, fake) == "stale" and len(sent) == 1  # once only
        with open(os.path.join(d, "watchdog-down.json")) as f:
            assert json.load(f)["id"] == "MID1"
        os.remove(os.path.join(d, "watchdog-down.json"))
        assert tick(s, t0 + 2000, fake) == "ok"            # a long gap = asleep, count again
        s["night"] = [0, 24]
        for t in (2060, 2120, 2180, 2240, 2300):
            tick(s, t0 + t, fake)
        assert len(sent) == 1, "no alarm at night"
    print("watchdog demo ok")


if __name__ == "__main__":
    if "--demo" in sys.argv:
        demo()
    else:
        sys.exit(main(sys.argv[1:]))
