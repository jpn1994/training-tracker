#!/usr/bin/python3
"""Training tracker: tiny stdlib-only web server.

Data lives as plain files under ./data so Claude (or any human) can read it:
  data/sessions/<id>.json   one file per gym session
  data/current.json         the session in progress (live view), if any
  data/next.json            plan for the next session (written by Claude)
  data/plans/<date>.json    plans queued for later days; becomes next.json on that date
  data/analyses/<id>.md     Claude's review of each finished session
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
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

import summarize

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
SESSIONS = os.path.join(DATA, "sessions")
ANALYSES = os.path.join(DATA, "analyses")
CURRENT = os.path.join(DATA, "current.json")
NEXT = os.path.join(DATA, "next.json")
PLANS = os.path.join(DATA, "plans")
STATIC = os.path.join(ROOT, "static")
LOGS = os.path.join(ROOT, "logs")
ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(-\d+)?$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TEXT_FILES = {"profile": "profile.md", "program": "program.md"}
HOME = os.path.expanduser("~")
CLAUDE_CANDIDATES = [os.environ.get("CLAUDE_BIN", ""), HOME + "/.local/bin/claude",
                     "/opt/homebrew/bin/claude", HOME + "/.claude/local/claude"]

jobs = {}  # session id -> {"status": "running"|"failed", "error": str}
jobs_lock = threading.Lock()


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
            sets.append(st)
        exercises.append({"name": name, "sets": sets, "notes": str(ex.get("notes", "")).strip()})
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
    # Id follows the date, so a date change renames the file.
    if not old or not old.startswith(s["date"]):
        s["id"] = new_id(s["date"])
    write_json(os.path.join(SESSIONS, s["id"] + ".json"), s)
    if old and old != s["id"] and os.path.exists(os.path.join(SESSIONS, old + ".json")):
        os.remove(os.path.join(SESSIONS, old + ".json"))
    rebuild_summary()
    return s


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


def run_analysis(sid):
    """Run Claude Code headless to write analyses/<sid>.md and next.json."""
    binary = claude_bin()
    with open(os.path.join(ROOT, "prompts", "analyse.md")) as f:
        prompt = f.read().replace("{id}", sid).replace("{date}", sid[:10])
    backup = open(NEXT).read() if os.path.exists(NEXT) else None
    log = os.path.join(LOGS, "analysis-%s.log" % sid)
    error = None
    try:
        with open(log, "w") as out:
            proc = subprocess.run(
                [binary, "-p", prompt, "--allowedTools", "Read", "Write", "Edit", "Glob", "--max-turns", "30"],
                cwd=ROOT, stdout=out, stderr=subprocess.STDOUT, timeout=900,
                env={"HOME": HOME, "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:" + os.path.dirname(binary),
                     "USER": os.environ.get("USER", ""), "LANG": "en_US.UTF-8"})
        if proc.returncode != 0:
            error = "Claude exited with code %d" % proc.returncode
        elif not os.path.exists(os.path.join(ANALYSES, sid + ".md")):
            error = "Claude finished without writing the analysis"
        else:
            try:
                ok = valid_plan(read_json(NEXT))
            except ValueError:
                ok = False
            if not ok:
                error = "Claude wrote an invalid next.json (previous plan restored)"
    except subprocess.TimeoutExpired:
        error = "Timed out after 15 minutes"
    except OSError as e:
        error = str(e)
    if error and backup is not None:
        try:
            if not valid_plan(read_json(NEXT)):
                raise ValueError
        except ValueError:
            with open(NEXT, "w") as f:
                f.write(backup)
    if error:
        try:
            error += ": " + open(log).read()[-400:].strip()
        except OSError:
            pass
    rebuild_summary()
    with jobs_lock:
        if error:
            jobs[sid] = {"status": "failed", "error": error}
        else:
            jobs.pop(sid, None)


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
        self.send_header("Content-Type", ctype + "; charset=utf-8")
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
        if path == "/api/sessions":
            return self.send(200, load_sessions())
        if path == "/api/summary":
            with open(os.path.join(DATA, "SUMMARY.md")) as f:
                return self.send(200, f.read(), "text/markdown")
        if path == "/api/current":
            return self.send(200, read_json(CURRENT))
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

    def do_PUT(self):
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
    print("Training tracker on http://0.0.0.0:%d (claude: %s)" % (port, claude_bin()), flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
