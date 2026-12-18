"""Home power watcher (and, with the SmartThings API plan, appliance clock sync).

Power: a device at home on wall power updates the HOME_HEARTBEAT repo variable every
minute ("<last ping epoch>,<boot epoch>"). No fresh ping = power (or internet) out.
Clocks: only when the ST_ENABLED repo variable is "1" (SmartThings now needs a paid plan);
otherwise the "Power back" alert says to tap Sync time in the SmartThings app.

Runs on a schedule in GitHub Actions. SmartThings access tokens last 24 hours and
each refresh token works only once, so the current pair is kept encrypted in
tokens.enc and committed back by the workflow whenever it changes.
"""

import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

API = "https://api.smartthings.com/v1"
TOKEN_URL = "https://auth-global.api.smartthings.com/oauth/token"
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tokens.enc")
REFRESH_MARGIN = 2 * 3600  # renew when less than 2 hours of access remain

CLIENT_ID = os.environ.get("ST_CLIENT_ID", "")
CLIENT_SECRET = os.environ.get("ST_CLIENT_SECRET", "")
TOKEN_KEY = os.environ["TOKEN_KEY"]
DEVICE_IDS = [d.strip() for d in os.environ.get("DEVICE_IDS", "").split(",") if d.strip()]
ST_ENABLED = os.environ.get("ST_ENABLED") == "1"   # SmartThings API (paid plan since Dec 15, 2026)
HEARTBEAT = os.environ.get("HOME_HEARTBEAT", "")    # "<last ping epoch>,<boot epoch>" from the home device
HEARTBEAT_STALE = int(os.environ.get("HEARTBEAT_STALE_MIN", "4")) * 60  # no ping this long = out
TIMEZONE = os.environ.get("CLOCK_TZ", "America/St_Thomas")
HOME_KEY = os.environ.get("HOME_KEY", "")
HOME_OUT = os.environ.get("HOME_OUT", "home.enc")   # encrypted house power status, published by the workflow
SEED_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seed.enc")
HISTORY_DAYS = 14
CLOCK_EVERY_MINUTES = 30   # outside of power coming back, set the clocks about this often
# WAPA Outage Watch's live status (public), for context in the alerts.
WAPA_STATUS = "https://api.github.com/repos/tmckague-Antilles/wapa-outage-alerts/contents/status.json?ref=status"
WATCH_FEEDER = os.environ.get("WATCH_FEEDER", "7A")


def openssl(args, data):
    return subprocess.run(
        ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-md", "sha256",
         "-pass", "env:TOKEN_KEY", *args],
        input=data, capture_output=True, check=True,
    ).stdout


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "rb") as f:
            return json.loads(openssl(["-d", "-a"], f.read()))
    # First run (or after re-authorizing): start from the refresh token stored as a secret.
    return {"refresh_token": os.environ["ST_INITIAL_REFRESH_TOKEN"], "expires_at": 0}


def save_state(state):
    with open(STATE_FILE, "wb") as f:
        f.write(openssl(["-e", "-a"], json.dumps(state).encode()))


def request(url, method="GET", body=None, headers=None):
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read() or b"{}")


def refresh(state):
    basic = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
    body = urllib.parse.urlencode({
        "grant_type": "refresh_token",
        "client_id": CLIENT_ID,
        "refresh_token": state["refresh_token"],
    }).encode()
    tok = request(TOKEN_URL, "POST", body, {
        "Authorization": f"Basic {basic}",
        "Content-Type": "application/x-www-form-urlencoded",
    })
    new_state = {
        **state,
        "access_token": tok["access_token"],
        "refresh_token": tok["refresh_token"],
        "expires_at": int(time.time()) + int(tok.get("expires_in", 86399)),
    }
    # Save before anything else: the old refresh token is now spent.
    save_state(new_state)
    print("Renewed SmartThings access")
    return new_state


def api(token, path, method="GET", payload=None):
    body = json.dumps(payload).encode() if payload is not None else None
    return request(f"{API}{path}", method, body, {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    })


def notify(title, message, priority=3, tags="electric_plug"):
    topic = os.environ.get("NTFY_TOPIC")
    if os.environ.get("DRY_RUN") == "1" or not topic:
        print(f"[alert{' (dry run)' if topic else ''}] P{priority} {title} | {message}")
        return
    try:
        request(f"https://ntfy.sh/{topic}", "POST", message.encode(),
                {"Title": title, "Tags": tags, "Priority": str(priority)})
        print(f"Sent alert: {title}")
    except Exception as e:  # an alert failure must not stop the clock sync
        print(f"Alert failed: {e}")


def parse_time(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def local(dt):
    return dt.astimezone(ZoneInfo(TIMEZONE)).strftime("%-I:%M %p on %a %b %-d")


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if dt else None


def short(dt):
    return dt.astimezone(ZoneInfo(TIMEZONE)).strftime("%-I:%M %p")


def span(minutes):
    return f"{minutes // 60} hr {minutes % 60} min" if minutes >= 60 else f"{minutes} min"


def wapa_status():
    """WAPA Outage Watch's latest status, or None. Never raises."""
    try:
        headers = {"Accept": "application/vnd.github.raw+json", "User-Agent": "appliance-clock-sync"}
        if os.environ.get("GH_TOKEN"):
            headers["Authorization"] = f"Bearer {os.environ['GH_TOKEN']}"
        return request(WAPA_STATUS, headers=headers)
    except Exception as e:
        print(f"WAPA status not read: {e}")
        return None


def wapa_window(wapa, when):
    """7A's rotation window covering `when` (with 30 min slack), as '2 PM-4 PM', or ''."""
    tz = ZoneInfo(TIMEZONE)
    day = when.astimezone(tz).date().isoformat()
    sched = ((wapa or {}).get("schedule") or {}).get("days", {}).get(day) or {}
    for w in sched.get("windows", []):
        if any(f["feeder"] == WATCH_FEEDER for f in w["feeders"]):
            base = datetime.fromisoformat(day).replace(tzinfo=tz)
            a = base + timedelta(minutes=int(w["start"][:2]) * 60 + int(w["start"][3:]))
            b = base + timedelta(minutes=int(w["end"][:2]) * 60 + int(w["end"][3:]))
            if a - timedelta(minutes=30) <= when <= b:
                return f"{short(a).replace(':00', '')}-{short(b).replace(':00', '')}"
    return ""


def wapa_note(wapa, out, when):
    """One line on what WAPA's map says, so an internet outage isn't mistaken for a power cut."""
    if not wapa:
        return ""
    gen = datetime.fromisoformat(wapa["generated"].replace("Z", "+00:00")) if wapa.get("generated") else None
    if wapa.get("error") or wapa.get("frozen_since") or wapa.get("stale") or not gen or \
            datetime.now(timezone.utc) - gen > timedelta(minutes=15):
        return "WAPA's outage map isn't reliable right now, so it can't confirm."
    listed = any(f.get("feeder") == WATCH_FEEDER and f.get("district") == "STTJ" for f in wapa.get("feeders", []))
    window = wapa_window(wapa, when)
    rot = f" It's in {WATCH_FEEDER}'s scheduled rotation ({window})." if window else ""
    if out:
        return (f"WAPA's map shows Feeder {WATCH_FEEDER} out too.{rot}" if listed else
                f"WAPA's map doesn't show Feeder {WATCH_FEEDER} out yet.{rot}"
                + ("" if window else " If it stays that way, it may be your internet rather than the power."))
    return f"WAPA's map still lists Feeder {WATCH_FEEDER} out." if listed else ""


def heartbeat_health(state, now):
    """The home device's heartbeat, shaped like SmartThings health: {"home": {...}}, or None
    if it hasn't been set up. Online = a ping within HEARTBEAT_STALE. When it comes back,
    the time is the device's boot (power restored) if that's after the outage began,
    otherwise its latest ping (internet came back, power never went)."""
    try:
        parts = [int(p) for p in HEARTBEAT.replace(" ", "").split(",") if p]
    except ValueError:
        print(f"HOME_HEARTBEAT isn't readable: {HEARTBEAT!r}")
        return None
    if not parts:
        return None
    last = datetime.fromtimestamp(parts[0], timezone.utc)
    boot = datetime.fromtimestamp(parts[1], timezone.utc) if len(parts) > 1 else None
    if (now - last).total_seconds() >= HEARTBEAT_STALE:
        return {"home": {"state": "OFFLINE", "lastUpdatedDate": iso(last)}}
    out_since = ((state.get("power") or {}).get("out_since"))
    back, rebooted = last, None
    if out_since and boot:
        rebooted = boot > datetime.fromisoformat(out_since)
        back = boot if rebooted else last
    return {"home": {"state": "ONLINE", "lastUpdatedDate": iso(back), "rebooted": rebooted}}


def check_power(state, health, now):
    """Alert on power out / back, judged by all appliances dropping off SmartThings.

    Returns (changed, came_back): whether the outage record in state changed and needs
    saving, and whether the power just came back.
    """
    online = [h for h in health.values() if h.get("state") == "ONLINE"]
    changed_at = [parse_time(h["lastUpdatedDate"]) for h in health.values() if h.get("lastUpdatedDate")]
    power = state.get("power")
    if power is None:  # first run: just record the current picture
        state["power"] = {"out_since": None if online else min(changed_at).isoformat(), "history": []}
        return True, False
    history = power.setdefault("history", [])

    if not online and not power["out_since"]:
        since = min(changed_at) if changed_at else now
        power["out_since"] = since.isoformat()
        wapa = wapa_status()
        notify("Power OUT at home", f"Power went out at {short(since)}. "
               + wapa_note(wapa, True, since), priority=5, tags="rotating_light,electric_plug")
        return True, False

    if online and power["out_since"]:
        since = datetime.fromisoformat(power["out_since"])
        back = min(parse_time(h["lastUpdatedDate"]) for h in online)
        minutes = max(0, int((back - since).total_seconds() // 60))
        history.append({"start": iso(since), "end": iso(back)})
        cutoff = iso(now - timedelta(days=HISTORY_DAYS))
        power["history"] = [h for h in history if (h.get("end_by") or h["end"]) >= cutoff]
        power["out_since"] = None
        power["back_at"] = iso(back)
        wapa = wapa_status()
        if any(h.get("rebooted") is False for h in online):
            history.pop()   # the home device never lost power: it was the internet
            power["history"] = [h for h in history if (h.get("end_by") or h["end"]) >= cutoff]
            notify("Home back online", f"Home was unreachable from {short(since)} to {short(back)} "
                   f"({span(minutes)}), but the power stayed on (the heartbeat device didn't restart), "
                   "so it was likely the internet. No clocks to fix.", priority=3, tags="globe_with_meridians")
            return True, False
        notify("Power back at home", f"Power came back at {short(back)}, after {span(minutes)} "
               f"(out since {short(since)}). "
               + ("Clocks are being reset now. " if ST_ENABLED else
                  "Open SmartThings and tap Sync time on the range and microwave. ")
               + wapa_note(wapa, False, back),
               priority=3, tags="white_check_mark,bulb")
        return True, True
    return False, False


def merge_seed(state):
    """One-off: outages recorded before history was kept (seed.enc, encrypted with TOKEN_KEY)."""
    power = state.get("power")
    if not power or power.get("seeded") or not os.path.exists(SEED_FILE):
        return False
    with open(SEED_FILE, "rb") as f:
        seed = json.loads(openssl(["-d", "-a"], f.read()))
    have = {h["start"] for h in power.get("history", [])}
    power["history"] = sorted([h for h in seed["history"] if h["start"] not in have] + power.get("history", []),
                              key=lambda h: h["start"])
    power["since"] = min(power.get("since") or seed["since"], seed["since"])
    power["seeded"] = True
    print(f"Merged {len(seed['history'])} earlier outages")
    return True


def publish_home(state, health, now):
    """Write the house's power status, encrypted with HOME_KEY, for WAPA Outage Watch."""
    if not HOME_KEY:
        return
    power = state.get("power") or {}
    online = sum(1 for h in health.values() if h.get("state") == "ONLINE")
    home = {
        "v": 1, "checked": iso(now), "on": online > 0, "out_since": power.get("out_since"),
        "back_at": power.get("back_at"), "online": online, "devices": len(health),
        "since": power.get("since"), "history": power.get("history", []),
    }
    blob = subprocess.run(
        ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "100000", "-md", "sha256", "-a", "-A", "-pass", "env:HOME_KEY"],
        input=json.dumps(home, separators=(",", ":")).encode(), capture_output=True, check=True,
    ).stdout
    with open(HOME_OUT, "wb") as f:
        f.write(blob)


def sync_device(token, device_id, health, now):
    name = api(token, f"/devices/{device_id}").get("label") or device_id
    if health.get("state") != "ONLINE":
        print(f"{name}: offline, skipping")
        return
    status = api(token, f"/devices/{device_id}/components/main/status")
    machine = status.get("ovenOperatingState", {}).get("machineState", {}).get("value")
    if machine in ("running", "paused"):
        print(f"{name}: in use ({machine}), skipping")
        return
    result = api(token, f"/devices/{device_id}/commands", "POST", {"commands": [{
        "component": "main",
        "capability": "execute",
        "command": "execute",
        "arguments": ["/configuration/vs/0", {"x.com.samsung.da.currentTime": now}],
    }]})
    print(f"{name}: set to {now} ({result['results'][0]['status']})")


def main():
    state = load_state()
    now_dt = datetime.now(timezone.utc).replace(microsecond=0)

    token, st_health = None, {}
    if ST_ENABLED:
        if state.get("expires_at", 0) - time.time() < REFRESH_MARGIN:
            state = refresh(state)
        token = state["access_token"]
        st_health = {d: api(token, f"/devices/{d}/health") for d in DEVICE_IDS}

    # Power: the home heartbeat when it's set up, else the appliances' SmartThings status.
    health = heartbeat_health(state, now_dt) or st_health
    if not health:
        print("No power source yet: set up the home heartbeat (HOME_HEARTBEAT) or ST_ENABLED=1")
        if merge_seed(state):
            save_state(state)
        return
    changed, came_back = check_power(state, health, now_dt)
    if merge_seed(state) or changed:
        save_state(state)
    publish_home(state, health, now_dt)
    print(f"{short(now_dt)}: " + ", ".join(f"{d[:8]} {h.get('state')}" for d, h in health.items()))

    if not ST_ENABLED:
        return
    # Clocks: right after the power comes back, and otherwise about every half hour.
    local_now = now_dt.astimezone(ZoneInfo(TIMEZONE))
    if not (came_back or local_now.minute % CLOCK_EVERY_MINUTES < 2 or os.environ.get("FORCE_CLOCKS") == "1"):
        return
    now = local_now.strftime("%Y-%m-%dT%H:%M:%S")
    failed = False
    for device_id in DEVICE_IDS:
        try:
            sync_device(token, device_id, st_health[device_id], now)
        except urllib.error.HTTPError as e:
            print(f"{device_id}: HTTP {e.code} {e.read()[:200]!r}")
            failed = True
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
