#!/usr/bin/python3
"""Training tracker: tiny stdlib-only web server.

Data lives as plain files under ./data so Claude (or any human) can read it:
  data/sessions/<id>.json   one file per gym session
  data/current.json         the session in progress (live view), if any
  data/next.json            plan for the next session (written by Claude)
  data/plans/<date>.json    plans queued for later days; becomes next.json on that date
  data/analyses/<id>.md     Claude's review of each finished session
  data/bodyweight.json      daily weigh-ins sent from Apple Health by an iOS Shortcut
  data/bodyfat.json         daily body fat % from the same scale, sent the same way
  data/goal.json            yearly gym goal (see goal.py)
  data/replan.json          last missed gym day that was replanned
  data/visits.json          when JP entered and left the gym (see fitnessup.py)
  data/busy.json            people in the gym per hour (see fitnessup.py)
  data/push.json            notification key, devices and settings (see notify.py)
  data/profile.md           goals, constraints, injuries
  data/program.md           the current training plan
  data/SUMMARY.md           auto-generated digest (rebuilt on every change)

When a session is finished, the Claude Code CLI is run headless with
prompts/analyse.md to write the analysis and the next plan.

Run: /usr/bin/python3 server.py [port]   (default 8090)
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote

import fitnessup
import goal
import notify
import summarize

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
SESSIONS = os.path.join(DATA, "sessions")
ANALYSES = os.path.join(DATA, "analyses")
CURRENT = os.path.join(DATA, "current.json")
NEXT = os.path.join(DATA, "next.json")
PLANS = os.path.join(DATA, "plans")
BODYWEIGHT = os.path.join(DATA, "bodyweight.json")
BODYFAT = os.path.join(DATA, "bodyfat.json")
STATIC = os.path.join(ROOT, "static")
LOGS = os.path.join(ROOT, "logs")
REPLAN = os.path.join(DATA, "replan.json")
VISITS = os.path.join(DATA, "visits.json")
GOAL = os.path.join(DATA, "goal.json")
# Files the browser may load from static/, besides the page itself.
ASSETS = {"/sw.js": "text/javascript", "/manifest.webmanifest": "application/manifest+json",
          "/apple-touch-icon.png": "image/png", "/icon-192.png": "image/png", "/icon-512.png": "image/png"}
ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(-\d+)?$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
# A weigh-in line: date, optional time (seconds and timezone are skipped), then the value.
WEIGHIN_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})(?:[ T](\d{1,2}):(\d{2})(?::\d{2}(?:\.\d+)?)?)?")
WEIGHIN_NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")
BODYWEIGHT_FILL_DAYS = 3  # a session takes the weigh-in from its day, or up to 3 days before
TEXT_FILES = {"profile": "profile.md", "program": "program.md"}
HOME = os.path.expanduser("~")
CLAUDE_CANDIDATES = [os.environ.get("CLAUDE_BIN", ""), HOME + "/.local/bin/claude",
                     "/opt/homebrew/bin/claude", HOME + "/.claude/local/claude"]

jobs = {}  # session id -> {"status": "running"|"failed", "error": str}
jobs_lock = threading.Lock()
notifier = None  # set at start
busy = fitnessup.Busy(DATA)
claude_lock = threading.Lock()  # reviews and replans both write next.json, so one at a time
replan_job = {"status": "idle"}  # or running, or failed with "error"
data_lock = threading.Lock()  # session saves and weigh-in imports both write session files


def load_sessions():
    out = []
    for name in sorted(os.listdir(SESSIONS)):
        if name.endswith(".json"):
            with open(os.path.join(SESSIONS, name)) as f:
                out.append(json.load(f))
    out.sort(key=lambda s: (s["date"], s["id"]))
    return out


def read_json(path):
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return json.load(f)


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=2)
    os.replace(tmp, path)


def new_id(date):
    taken = {n[:-5] for n in os.listdir(SESSIONS) if n.endswith(".json")}
    if date not in taken:
        return date
    n = 2
    while "%s-%d" % (date, n) in taken:
        n += 1
    return "%s-%d" % (date, n)


def num(v):
    if v in (None, ""):
        return None
    v = float(v)
    return int(v) if v.is_integer() else v


def clean_session(raw):
    """Validate and normalise a session posted from the UI."""
    date = str(raw.get("date", ""))
    if not DATE_RE.match(date):
        raise ValueError("date must be YYYY-MM-DD")
    exercises = []
    for ex in raw.get("exercises", []):
        name = str(ex.get("name", "")).strip()
        if not name:
            continue
        sets = []
        for s in ex.get("sets", []):
            st = {
                "reps": num(s.get("reps")),
                "weight_kg": num(s.get("weight_kg")),
                "rpe": num(s.get("rpe")),
                "rest_s": num(s.get("rest_s")),
            }
            if st["reps"] is None and st["weight_kg"] is None:
                continue
            # Local time the set was ticked done (when the rest timer started).
            if isinstance(s.get("done_at"), str) and TIMESTAMP_RE.match(s["done_at"]):
                st["done_at"] = s["done_at"]
            sets.append(st)
        e = {"name": name, "sets": sets, "notes": str(ex.get("notes", "")).strip()}
        pos = num(ex.get("planned_pos"))  # 1-based position in the plan; absent if added on the day
        if pos:
            e["planned_pos"] = int(pos)
        exercises.append(e)
    return {
        "id": raw.get("id") or None,
        "date": date,
        "title": str(raw.get("title", "")).strip(),
        "duration_min": num(raw.get("duration_min")),
        "bodyweight_kg": num(raw.get("bodyweight_kg")),
        "energy": num(raw.get("energy")),
        "notes": str(raw.get("notes", "")).strip(),
        "exercises": exercises,
    }


def save_session(s):
    """Write a cleaned session, assigning or renaming its id. Returns it."""
    old = s["id"]
    if old and not ID_RE.match(old):
        raise ValueError("bad id")
    with data_lock:
        if s["bodyweight_kg"] is None:
            s["bodyweight_kg"] = bodyweight_for(s["date"], load_bodyweight())
        # Id follows the date, so a date change renames the file.
        if not old or not old.startswith(s["date"]):
            s["id"] = new_id(s["date"])
        write_json(os.path.join(SESSIONS, s["id"] + ".json"), s)
        if old and old != s["id"] and os.path.exists(os.path.join(SESSIONS, old + ".json")):
            os.remove(os.path.join(SESSIONS, old + ".json"))
        rebuild_summary()
    return s


# ---------- Bodyweight from Apple Health (sent by an iOS Shortcut) ----------

def load_daily(path):
    """A {"YYYY-MM-DD": {<value key>: n, "time": "HH:MM"}} file, one reading per day."""
    try:
        rows = read_json(path)
    except ValueError:
        rows = None
    return rows if isinstance(rows, dict) else {}


def load_bodyweight():
    """{"YYYY-MM-DD": {"kg": 78.4, "time": "07:10"}}, one weigh-in per day."""
    return load_daily(BODYWEIGHT)


def parse_lines(items):
    """[(date, "HH:MM" or "", value, text after the date)] from lines like "2026-11-17 07:10,78,4 kg"."""
    out = []
    for item in items:
        if isinstance(item, dict):
            item = "%s %s,%s %s" % (item.get("date", ""), item.get("time", ""),
                                    item.get("kg", item.get("pct", item.get("value", ""))), item.get("unit", ""))
        line = str(item)
        m = WEIGHIN_DATE_RE.search(line)
        if not m:
            continue
        rest = line[m.end():]
        if "," in rest:  # "date time,value": the value itself may use a decimal comma
            rest = rest.split(",", 1)[1]
        n = WEIGHIN_NUM_RE.search(rest)
        if not n:
            continue
        hhmm = "%02d:%s" % (int(m.group(2)), m.group(3)) if m.group(2) else ""
        out.append((m.group(1), hhmm, float(n.group().replace(",", ".")), rest))
    return out


def parse_weighins(body):
    """Weigh-ins in a request body, as (weights, body_fats), each [(date, "HH:MM" or "", value)].

    The Shortcut sends JSON {"samples": "<weight lines>", "fat": "<body fat lines>"}, one sample
    per line like "2026-11-17 07:10,78,4 kg" or "2026-11-17 07:10,18,5 %". A line with "%" is
    body fat wherever it is. Also accepted: plain text lines, form-encoded samples=...&fat=...,
    a JSON list, or {"date": ..., "kg": ...}. Decimal commas, lb, and body fat sent as a
    fraction (0.185) are handled.
    """
    try:
        data = json.loads(body)
    except ValueError:
        data = body
        if re.match(r"^(samples|fat)=", body):
            data = {k: v[0] for k, v in parse_qs(body).items()}
    if isinstance(data, dict):
        groups = ([(data.get("samples", ""), "kg"), (data.get("fat", ""), "pct")]
                  if "samples" in data or "fat" in data else [([data], "kg")])
    else:
        groups = [(data, "kg")]
    weights, fats = [], []
    for items, kind in groups:
        if isinstance(items, str):
            items = items.splitlines()
        if not isinstance(items, list):
            continue
        for day, hhmm, v, rest in parse_lines(items):
            if kind == "pct" or "%" in rest:
                if v <= 1:  # HealthKit keeps body fat as a fraction
                    v *= 100
                if 3 <= v <= 60:
                    fats.append((day, hhmm, round(v, 1)))
            else:
                if re.search(r"\blbs?\b", rest, re.I):
                    v *= 0.45359237
                if 25 <= v <= 300:
                    weights.append((day, hhmm, round(v, 2)))
    return weights, fats


def merge_daily(path, samples, key):
    """Add (date, time, value) readings to a daily file, keeping the earliest of each day (the morning one)."""
    rows = load_daily(path)
    added = updated = 0
    for day, hhmm, v in samples:
        new = {key: v, "time": hhmm} if hhmm else {key: v}
        old = rows.get(day)
        if old is None:
            added += 1
        else:
            t_new, t_old = hhmm or "99:99", old.get("time") or "99:99"
            if t_new > t_old or (t_new == t_old and old.get(key) == v):
                continue
            updated += 1
        rows[day] = new
    rows = dict(sorted(rows.items()))
    write_json(path, rows)
    return rows, added, updated


def bodyweight_for(day, bw):
    """The weigh-in on that day, or the latest one up to BODYWEIGHT_FILL_DAYS before it."""
    d = datetime.strptime(day, "%Y-%m-%d").date()
    for back in range(BODYWEIGHT_FILL_DAYS + 1):
        w = bw.get((d - timedelta(days=back)).isoformat())
        if w:
            return w.get("kg")
    return None


def fill_session_bodyweights(bw):
    """Fill bodyweight_kg on sessions that have none. Returns how many were filled."""
    filled = 0
    for name in os.listdir(SESSIONS):
        if not name.endswith(".json"):
            continue
        p = os.path.join(SESSIONS, name)
        s = read_json(p)
        if s.get("bodyweight_kg") is None:
            kg = bodyweight_for(s["date"], bw)
            if kg is not None:
                s["bodyweight_kg"] = kg
                write_json(p, s)
                filled += 1
    return filled


def import_weighins(body):
    weights, fats = parse_weighins(body)
    if not weights and not fats:
        first = (body.strip().splitlines() or [""])[0][:120]
        raise ValueError('No weigh-ins found. Send one per line like "2026-11-17 07:10,78.4 kg" '
                         "(date as yyyy-MM-dd). Got: %r" % first)
    with data_lock:
        bw, added, updated = merge_daily(BODYWEIGHT, weights, "kg") if weights else (load_bodyweight(), 0, 0)
        bf, fat_added, fat_updated = merge_daily(BODYFAT, fats, "pct") if fats else (load_daily(BODYFAT), 0, 0)
        filled = fill_session_bodyweights(bw)
        rebuild_summary()
    latest = dict(bw[max(bw)], date=max(bw)) if bw else None
    latest_fat = dict(bf[max(bf)], date=max(bf)) if bf else None
    said = []
    if latest:
        said.append("%s kg on %s" % (summarize.fmt(latest["kg"]), latest["date"]))
    if latest_fat:
        said.append("%s%% body fat on %s" % (summarize.fmt(latest_fat["pct"]), latest_fat["date"]))
    return {"received": len(weights), "added": added, "updated": updated, "days": len(bw),
            "sessions_filled": filled, "latest": latest,
            "body_fat": {"received": len(fats), "added": fat_added, "updated": fat_updated,
                         "days": len(bf), "latest": latest_fat},
            "message": "%s. %d new weight day(s), %d new body fat day(s), %d session(s) filled." % (
                ", ".join(said), added, fat_added, filled)}


def rebuild_summary():
    with open(os.path.join(DATA, "SUMMARY.md"), "w") as f:
        f.write(summarize.build(DATA))


def claude_bin():
    for p in CLAUDE_CANDIDATES:
        if p and os.access(p, os.X_OK):
            return p
    return None


def valid_plan(plan):
    return (isinstance(plan, dict) and isinstance(plan.get("exercises"), list) and plan["exercises"]
            and all(isinstance(e.get("name"), str) and isinstance(e.get("sets"), list) for e in plan["exercises"]))


def promote_plan():
    """If a plan was queued for today (data/plans/<date>.json), make it next.json.

    A next.json already written for today (by a later analysis) wins; the queued file is dropped.
    """
    today = datetime.now().strftime("%Y-%m-%d")
    p = os.path.join(PLANS, today + ".json")
    try:
        if not os.path.exists(p):
            return
        if (read_json(NEXT) or {}).get("for_date") == today:
            os.remove(p)
        elif valid_plan(read_json(p)):
            os.replace(p, NEXT)
            rebuild_summary()
    except (OSError, ValueError):
        pass


def run_claude(prompt, log):
    """Run Claude Code headless with file access only. Returns an error text or None."""
    binary = claude_bin()
    if not binary:
        return "Claude Code isn't installed on this Mac"
    try:
        with open(log, "w") as out:
            proc = subprocess.run(
                [binary, "-p", prompt, "--allowedTools", "Read", "Write", "Edit", "Glob", "--max-turns", "30"],
                cwd=ROOT, stdout=out, stderr=subprocess.STDOUT, timeout=900,
                env={"HOME": HOME, "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:" + os.path.dirname(binary),
                     "USER": os.environ.get("USER", ""), "LANG": "en_US.UTF-8"})
        return "Claude exited with code %d" % proc.returncode if proc.returncode else None
    except subprocess.TimeoutExpired:
        return "Timed out after 15 minutes"
    except OSError as e:
        return str(e)


def snapshot(paths):
    return {p: open(p).read() if os.path.exists(p) else None for p in paths}


def restore(files):
    for p, text in files.items():
        if text is None:
            if os.path.exists(p):
                os.remove(p)
        else:
            with open(p, "w") as f:
                f.write(text)


def plan_ok(path, day=None):
    try:
        plan = read_json(path)
    except ValueError:
        return False
    return bool(valid_plan(plan)) and (day is None or plan.get("for_date") == day)


def with_log(error, log):
    try:
        text = open(log).read()[-400:].strip()
    except OSError:
        return error
    if re.search(r"authenticat|log ?in|OAuth", text, re.I) and error.startswith("Claude exited"):
        return "Claude Code is signed out on the Mac. Open Terminal there, run: claude auth login, then try again here."
    return error + ": " + text


def run_analysis(sid):
    """Run Claude Code headless to write analyses/<sid>.md and next.json."""
    with open(os.path.join(ROOT, "prompts", "analyse.md")) as f:
        prompt = f.read().replace("{id}", sid).replace("{date}", sid[:10])
    log = os.path.join(LOGS, "analysis-%s.log" % sid)
    with claude_lock:
        backup = snapshot([NEXT])
        error = run_claude(prompt, log)
        if not error and not os.path.exists(os.path.join(ANALYSES, sid + ".md")):
            error = "Claude finished without writing the analysis"
        if not error and not plan_ok(NEXT):
            error = "Claude wrote an invalid next.json (previous plan restored)"
        if error:
            if backup[NEXT] is not None and not plan_ok(NEXT):
                restore(backup)
            error = with_log(error, log)
        rebuild_summary()
    with jobs_lock:
        if error:
            jobs[sid] = {"status": "failed", "error": error}
        else:
            jobs.pop(sid, None)
    if notifier:
        session = read_json(os.path.join(SESSIONS, sid + ".json")) or {}
        notifier.review(session.get("title") or sid, not error)


# ---------- Replanning the week after a missed gym day ----------

def gym_days():
    return (goal.load(DATA) or {}).get("days") or goal.DEFAULT_DAYS


def missed_days(days, last_session, today, skip_today=False, handled=""):
    """Gym days after the last session that passed without training. handled: skip those up to that date."""
    d, out = date.fromisoformat(last_session) + timedelta(days=1), []
    while d < today or (skip_today and d == today):
        if d.weekday() in days and d.isoformat() > handled:
            out.append(d)
        d += timedelta(days=1)
    return out


def days_to_plan(days, first):
    """The next gym day from `first` on, and the gym days after it in the same week."""
    while first.weekday() not in days:
        first += timedelta(days=1)
    return [first + timedelta(days=i) for i in range(7 - first.weekday()) if (first + timedelta(days=i)).weekday() in days]


def pending_misses(today, skip_today=False, force=False):
    sessions = load_sessions()
    if not sessions or sessions[-1]["date"] >= today.isoformat():
        return [], None
    state = read_json(REPLAN) or {}
    new = missed_days(gym_days(), sessions[-1]["date"], today, skip_today, "" if force else state.get("handled", ""))
    if not new:
        return [], None
    return missed_days(gym_days(), sessions[-1]["date"], today, skip_today), sessions[-1]


def run_replan(skip_today=False, force=False):
    """Have Claude rewrite next.json and the rest of the week. Everything is put back if it fails."""
    error = None
    with claude_lock:
        today = date.today()
        missed, last = pending_misses(today, skip_today, force)
        if missed and not os.path.exists(CURRENT):
            dates = days_to_plan(gym_days(), today + timedelta(days=1 if skip_today else 0))
            files = {NEXT if i == 0 else os.path.join(PLANS, d.isoformat() + ".json"): d.isoformat() for i, d in enumerate(dates)}
            name = lambda d: d.strftime("%A %Y-%m-%d")
            rebuild_summary()
            with open(os.path.join(ROOT, "prompts", "replan.md")) as f:
                prompt = f.read()
            for k, v in (("today", name(today)), ("missed", ", ".join(map(name, missed))),
                         ("last", "%s, %s" % (last["id"], last["title"])), ("dates", ", ".join(map(name, dates))),
                         ("files", "\n".join("- `%s` for %s" % (os.path.relpath(p, ROOT), d) for p, d in files.items()))):
                prompt = prompt.replace("{%s}" % k, v)
            log = os.path.join(LOGS, "replan-%s.log" % today)
            backup = snapshot(files)
            error = run_claude(prompt, log)
            if not error and not all(plan_ok(p, d) for p, d in files.items()):
                error = "Claude didn't write a valid plan for every day"
            if error:
                restore(backup)
                error = with_log(error, log)
            else:
                write_json(REPLAN, {"handled": missed[-1].isoformat()})
                archive_plans(dates[0].isoformat())
            rebuild_summary()
    replan_job.clear()
    replan_job.update({"status": "failed", "error": error} if error else {"status": "idle"})


def archive_plans(before):
    """Move queued plans whose day has passed (or is now next.json) out of the queue."""
    old = os.path.join(PLANS, "old")
    os.makedirs(old, exist_ok=True)
    for n in os.listdir(PLANS):
        if n.endswith(".json") and n[:-5] <= before:
            os.replace(os.path.join(PLANS, n), os.path.join(old, n))


def start_replan(skip_today=False, force=False):
    with jobs_lock:
        if replan_job["status"] == "running":
            return
        replan_job.clear()
        replan_job["status"] = "running"
    threading.Thread(target=replan_safely, args=(skip_today, force), daemon=True).start()


def replan_safely(skip_today, force):
    try:
        run_replan(skip_today, force)
    except Exception as e:  # never leave the app saying "replanning" forever
        replan_job.clear()
        replan_job.update({"status": "failed", "error": repr(e)})


def watch_misses():
    """After midnight, replan if the day before was a missed gym day. A failed try is repeated every 3 hours."""
    tried = None
    while True:
        try:
            discard_false_start()
            today, slot = date.today(), datetime.now().strftime("%Y-%m-%d ") + str(datetime.now().hour // 3)
            if tried != slot and claude_bin() and not os.path.exists(CURRENT):
                if pending_misses(today)[0]:
                    start_replan()
                tried = slot
        except Exception as e:
            sys.stderr.write("replan check: %r\n" % e)
        time.sleep(60)


# ---------- Starting on arrival (the entry at Fitness UP, or an iPhone automation calling /api/arrive) ----------

AUTO_DISCARD_MIN = 120  # an automatic start with no set done by then was a false alarm


ENTRY_FRESH_MIN = 90  # an entry seen later than this doesn't start anything


def arrive(now=None, entered=False):
    """Start today's session from the plan. Returns (started, message for the phone).

    entered: Fitness UP registered the entry at `now`, so it counts on any day of the week.
    """
    now = now or datetime.now()
    today = now.date().isoformat()
    if not entered and now.weekday() not in gym_days():
        return False, "Not a gym day, so nothing was started."
    if any(s["date"] == today for s in load_sessions()):
        return False, "Today's session is already logged."
    promote_plan()
    plan = read_json(NEXT)
    if not valid_plan(plan):
        return False, "There is no plan to start. Open the app to start an empty session."
    # Same shape as the Start button in static/index.html makes.
    cur = {"date": today, "started_at": int(now.timestamp() * 1000), "title": plan.get("title") or "Session", "notes": "", "energy": "",
           "auto": True, "exercises": [
               {"name": e["name"], "cue": e.get("notes") or "", "notes": "", "plan_pos": i + 1, "rest_s": e.get("rest_s"),
                "rest_next_s": e.get("rest_next_s"), "warmup": e.get("warmup"), "warmup_must": bool(e.get("warmup_must")),
                "sets": [{"weight_kg": st.get("weight_kg"), "reps": 10 if st.get("reps") is None else st["reps"],
                          "target_kg": st.get("weight_kg"), "done": False} for st in e["sets"]]}
               for i, e in enumerate(plan["exercises"])]}
    with data_lock:
        if os.path.exists(CURRENT):
            return False, "A session is already in progress."
        write_json(CURRENT, cur)
    return True, "%s started. Open the app to log your sets." % cur["title"].split(" (session")[0]


def announce(message):
    notifier.send_async("You're at the gym", message, tag="arrive", ttl=1800, urgency="high")


def check_visit(now=None):
    """Save today's entry and exit. A new entry starts the session, once: discarding it doesn't bring it back."""
    now = now or datetime.now()
    day = now.date().isoformat()
    seen = load_daily(VISITS)
    visit = busy.visit(day)
    if not visit or visit == seen.get(day):
        return False
    new = day not in seen
    seen[day] = visit
    write_json(VISITS, dict(sorted(seen.items())))
    entered = datetime.strptime(day + " " + visit["in"], "%Y-%m-%d %H:%M:%S")
    if not new or "out" in visit or now - entered > timedelta(minutes=ENTRY_FRESH_MIN):
        return False
    started, message = arrive(entered, True)
    if started:
        announce(message)
    return started


def visit_wait(now):
    """Minutes to the next check: often around the usual time on gym days."""
    return 2 if now.weekday() in gym_days() and 7 <= now.hour < 10 else 10


def watch_visits():
    while True:
        now = datetime.now()
        try:
            if 7 <= now.hour < 23 and "out" not in load_daily(VISITS).get(now.date().isoformat(), {}):
                check_visit(now)
        except Exception as e:  # offline, or their site changed: try again next time
            sys.stderr.write("visit check: %s\n" % type(e).__name__)
        time.sleep(60 * visit_wait(now))


def discard_false_start(now=None):
    """Remove an automatic start that was never used, so it can't hide a missed day."""
    with data_lock:
        cur = read_json(CURRENT)
        if not cur or not cur.get("auto") or any(st.get("done") for e in cur.get("exercises", []) for st in e.get("sets", [])):
            return False
        if ((now or datetime.now()).timestamp() - cur["started_at"] / 1000) < AUTO_DISCARD_MIN * 60:
            return False
        os.remove(CURRENT)
        return True


def start_analysis(sid):
    """Returns the status after trying to start. Never runs two at once for one id."""
    with jobs_lock:
        if jobs.get(sid, {}).get("status") == "running":
            return "running"
        if not claude_bin():
            return "unavailable"
        jobs[sid] = {"status": "running"}
    threading.Thread(target=run_analysis, args=(sid,), daemon=True).start()
    return "running"


def analysis_status(sid):
    with jobs_lock:
        job = dict(jobs.get(sid, {}))
    p = os.path.join(ANALYSES, sid + ".md")
    if job.get("status") == "running":
        return {"id": sid, "status": "running"}
    if job.get("status") == "failed":
        return {"id": sid, "status": "failed", "error": job.get("error", "")}
    if os.path.exists(p):
        return {"id": sid, "status": "done", "markdown": open(p).read()}
    return {"id": sid, "status": "none" if claude_bin() else "unavailable"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    def send(self, code, body, ctype="application/json"):
        if not isinstance(body, bytes):
            body = (json.dumps(body, indent=1) if ctype == "application/json" else body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype if ctype.startswith("image/") else ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n).decode() if n else ""

    def do_GET(self):
        path = unquote(self.path.split("?")[0])
        if path in ("/", "/index.html"):
            with open(os.path.join(STATIC, "index.html"), "rb") as f:
                return self.send(200, f.read(), "text/html")
        if path in ASSETS:
            with open(os.path.join(STATIC, path[1:]), "rb") as f:
                return self.send(200, f.read(), ASSETS[path])
        if path == "/api/goal":
            g = goal.load(DATA)
            return self.send(200, goal.progress(g, [s["date"] for s in load_sessions()]) if g else None)
        if path == "/api/busy":
            return self.send(200, busy.info())
        if path == "/api/replan":
            return self.send(200, dict(replan_job, gym_days=gym_days(), available=bool(claude_bin())))
        if path == "/api/push":
            return self.send(200, notifier.info())
        if path == "/api/sessions":
            return self.send(200, load_sessions())
        if path == "/api/summary":
            with open(os.path.join(DATA, "SUMMARY.md")) as f:
                return self.send(200, f.read(), "text/markdown")
        if path == "/api/current":
            return self.send(200, read_json(CURRENT))
        if path == "/api/bodyweight":
            return self.send(200, {"weight": load_bodyweight(), "body_fat": load_daily(BODYFAT)})
        if path == "/api/next":
            promote_plan()
            return self.send(200, read_json(NEXT))
        if path == "/api/analysis":
            sessions = load_sessions()
            return self.send(200, analysis_status(sessions[-1]["id"]) if sessions else None)
        m = re.match(r"^/api/analysis/([\w-]+)$", path)
        if m and ID_RE.match(m.group(1)):
            return self.send(200, analysis_status(m.group(1)))
        m = re.match(r"^/api/(profile|program)$", path)
        if m:
            p = os.path.join(DATA, TEXT_FILES[m.group(1)])
            text = open(p).read() if os.path.exists(p) else ""
            return self.send(200, text, "text/markdown")
        self.send(404, {"error": "not found"})

    def do_POST(self):
        if self.path == "/api/bodyweight":
            try:
                return self.send(200, import_weighins(self.body()))
            except ValueError as e:
                return self.send(400, {"error": str(e)})
        if self.path == "/api/arrive":
            started, message = arrive()
            if started:
                announce(message)
            return self.send(200, {"started": started, "message": message})
        if self.path == "/api/replan":  # {"skip_today": true} when JP can't train today
            try:
                skip = json.loads(self.body() or "{}").get("skip_today") is True
            except (ValueError, AttributeError) as e:
                return self.send(400, {"error": str(e)})
            if os.path.exists(CURRENT):
                return self.send(400, {"error": "Finish or discard the session first"})
            start_replan(skip, True)
            return self.send(200, replan_job)
        if self.path.startswith("/api/push/"):
            return self.push_action(self.path[len("/api/push/"):])
        if self.path in ("/api/sessions", "/api/finish"):
            try:
                s = save_session(clean_session(json.loads(self.body())))
            except (ValueError, TypeError) as e:
                return self.send(400, {"error": str(e)})
            if self.path == "/api/finish":
                if os.path.exists(CURRENT):
                    os.remove(CURRENT)
                s["analysis"] = start_analysis(s["id"])
            return self.send(200, s)
        m = re.match(r"^/api/analysis/([\w-]+)$", self.path)
        if m and ID_RE.match(m.group(1)):
            if not os.path.exists(os.path.join(SESSIONS, m.group(1) + ".json")):
                return self.send(404, {"error": "no such session"})
            p = os.path.join(ANALYSES, m.group(1) + ".md")
            if os.path.exists(p):
                os.remove(p)  # re-run replaces the old review
            start_analysis(m.group(1))
            return self.send(200, analysis_status(m.group(1)))
        self.send(404, {"error": "not found"})

    def push_action(self, action):
        try:
            data = json.loads(self.body() or "{}")
            if action == "subscribe":
                notifier.subscribe(data)
            elif action == "unsubscribe":
                notifier.unsubscribe(data.get("endpoint"))
            elif action == "settings":
                notifier.update_settings(data)
            elif action == "rest":  # {"seconds": 90, "body": "..."}; seconds null cancels
                sec = data.get("seconds")
                notifier.rest(None if sec is None else max(0, min(float(sec), 1800)), str(data.get("body", ""))[:120])
                return self.send(200, {"ok": True})
            elif action == "test":
                ok, error = notifier.send("Notifications work", "This is what a reminder looks like.", tag="test")
                return self.send(200 if ok else 502, {"ok": True} if ok else {"error": error or "No device is subscribed"})
            else:
                return self.send(404, {"error": "not found"})
        except (ValueError, TypeError, AttributeError) as e:
            return self.send(400, {"error": str(e)})
        self.send(200, notifier.info())

    def do_PUT(self):
        if self.path == "/api/goal":
            try:
                g = goal.clean(json.loads(self.body()))
            except (ValueError, TypeError) as e:
                return self.send(400, {"error": str(e)})
            with data_lock:
                write_json(GOAL, g)
                rebuild_summary()
            return self.send(200, goal.progress(g, [s["date"] for s in load_sessions()]))
        if self.path == "/api/current":
            try:
                cur = json.loads(self.body())
            except ValueError as e:
                return self.send(400, {"error": str(e)})
            cur["saved_at"] = datetime.now().isoformat(timespec="seconds")
            write_json(CURRENT, cur)
            return self.send(200, {"ok": True})
        m = re.match(r"^/api/(profile|program)$", self.path)
        if not m:
            return self.send(404, {"error": "not found"})
        with open(os.path.join(DATA, TEXT_FILES[m.group(1)]), "w") as f:
            f.write(self.body())
        rebuild_summary()
        self.send(200, {"ok": True})

    def do_DELETE(self):
        if self.path == "/api/current":
            if os.path.exists(CURRENT):
                os.remove(CURRENT)
            return self.send(200, {"ok": True})
        m = re.match(r"^/api/sessions/([\w-]+)$", self.path)
        if not m or not ID_RE.match(m.group(1)):
            return self.send(404, {"error": "not found"})
        p = os.path.join(SESSIONS, m.group(1) + ".json")
        if os.path.exists(p):
            os.remove(p)
        rebuild_summary()
        self.send(200, {"ok": True})


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8090
    for d in (SESSIONS, ANALYSES, PLANS, LOGS):
        os.makedirs(d, exist_ok=True)
    rebuild_summary()
    notifier = notify.Notifier(DATA)
    threading.Thread(target=notifier.run, daemon=True).start()
    threading.Thread(target=watch_misses, daemon=True).start()
    busy.start()
    threading.Thread(target=watch_visits, daemon=True).start()
    print("Training tracker on http://0.0.0.0:%d (claude: %s)" % (port, claude_bin()), flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
