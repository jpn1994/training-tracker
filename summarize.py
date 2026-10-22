#!/usr/bin/python3
"""Builds data/SUMMARY.md: a compact digest of all training data for Claude.

Run standalone to print it: /usr/bin/python3 summarize.py
"""
import json
import os
from collections import OrderedDict, defaultdict
from datetime import date, timedelta


def e1rm(weight, reps):
    """Epley estimated one-rep max; only meaningful for sets of 1-12 reps."""
    if not weight or not reps or reps > 12:
        return None
    return round(weight * (1 + reps / 30.0), 1) if reps > 1 else weight


def fmt(n):
    if n is None:
        return "-"
    return str(int(n)) if float(n).is_integer() else str(n)


def fmt_set(s):
    w, r, rpe = s.get("weight_kg"), s.get("reps"), s.get("rpe")
    out = ("%sx%s" % (fmt(w), fmt(r))) if w is not None else ("BWx%s" % fmt(r))
    return out + ("@%s" % fmt(rpe) if rpe is not None else "")


def week_start(d):
    return d - timedelta(days=d.weekday())


def read(path):
    return open(path).read().strip() if os.path.exists(path) else ""


def build(data_dir):
    sess_dir = os.path.join(data_dir, "sessions")
    sessions = []
    for n in os.listdir(sess_dir):
        if n.endswith(".json"):
            with open(os.path.join(sess_dir, n)) as f:
                sessions.append(json.load(f))
    sessions.sort(key=lambda s: (s["date"], s["id"]))

    L = ["# Training summary", "",
         "_Auto-generated from data/ on every change. Do not edit by hand._", ""]
    L += ["## Profile", "", read(os.path.join(data_dir, "profile.md")) or "_(empty)_", ""]
    L += ["## Current program", "", read(os.path.join(data_dir, "program.md")) or "_(empty)_", ""]

    nxt_path = os.path.join(data_dir, "next.json")
    if os.path.exists(nxt_path):
        try:
            nxt = json.load(open(nxt_path))
            L += ["## Next session plan (data/next.json)", "",
                  "%s, planned for %s (based on %s). Focus: %s" % (
                      nxt.get("title", ""), nxt.get("for_date", "?"), nxt.get("based_on", "?"), nxt.get("focus", "")), ""]
            for ex in nxt.get("exercises", []):
                line = "- %s: %s" % (ex["name"], ", ".join(fmt_set(st) for st in ex.get("sets", [])))
                if ex.get("notes"):
                    line += " - %s" % ex["notes"]
                rest = [r for r in (ex.get("rest_s") and "rest %ss" % fmt(ex["rest_s"]),
                                    ex.get("rest_next_s") and "%ss before next" % fmt(ex["rest_next_s"])) if r]
                if rest:
                    line += " [%s]" % ", ".join(rest)
                if ex.get("warmup"):
                    line += " [warm-up%s: %s]" % (" required" if ex.get("warmup_must") else "", ", ".join(fmt_set(st) for st in ex["warmup"]))
                L.append(line)
            L.append("")
        except (ValueError, KeyError):
            L += ["## Next session plan", "", "_data/next.json is invalid._", ""]

    an_dir = os.path.join(data_dir, "analyses")
    analyses = sorted(n for n in os.listdir(an_dir) if n.endswith(".md")) if os.path.isdir(an_dir) else []
    if analyses:
        body = read(os.path.join(an_dir, analyses[-1])).replace("\n## ", "\n#### ")
        L += ["## Latest analysis (%s)" % analyses[-1][:-3], "", body.replace("## ", "#### ", 1) if body.startswith("## ") else body, ""]

    if not sessions:
        return "\n".join(L + ["## Sessions", "", "_No sessions logged yet._", ""])

    first, last = sessions[0]["date"], sessions[-1]["date"]
    L += ["## Overview", "",
          "- Sessions logged: %d (%s to %s)" % (len(sessions), first, last),
          "- Days since last session (as of %s): %d" % (
              date.today(), (date.today() - date.fromisoformat(last)).days)]
    bws = [(s["date"], s["bodyweight_kg"]) for s in sessions if s.get("bodyweight_kg")]
    if bws:
        L.append("- Bodyweight: %s kg (%s) -> %s kg (%s)" % (bws[0][1], bws[0][0], bws[-1][1], bws[-1][0]))
    L.append("")

    # Weekly frequency and hard sets (sets with reps logged) per exercise.
    weeks = OrderedDict()
    for s in sessions:
        wk = week_start(date.fromisoformat(s["date"]))
        w = weeks.setdefault(wk, {"sessions": 0, "sets": 0, "volume": 0.0})
        w["sessions"] += 1
        for ex in s["exercises"]:
            for st in ex["sets"]:
                w["sets"] += 1
                w["volume"] += (st.get("weight_kg") or 0) * (st.get("reps") or 0)
    L += ["## Weekly load", "", "| Week of | Sessions | Sets | Volume (kg x reps) |", "|---|---|---|---|"]
    for wk, w in weeks.items():
        L.append("| %s | %d | %d | %s |" % (wk, w["sessions"], w["sets"], fmt(round(w["volume"]))))
    L.append("")

    # Per-exercise progression: best set of each session.
    hist = defaultdict(list)
    for s in sessions:
        for ex in s["exercises"]:
            if not ex["sets"]:
                continue
            best = max(ex["sets"], key=lambda st: (e1rm(st.get("weight_kg"), st.get("reps")) or 0,
                                                    st.get("weight_kg") or 0, st.get("reps") or 0))
            vol = sum((st.get("weight_kg") or 0) * (st.get("reps") or 0) for st in ex["sets"])
            hist[ex["name"]].append((s["date"], best, len(ex["sets"]), vol))
    L += ["## Exercise progression", "",
          "Best set per session (weight x reps @RPE), estimated 1RM (Epley), sets, volume.", ""]
    for name in sorted(hist, key=lambda n: (-len(hist[n]), n.lower())):
        rows = hist[name]
        e = [e1rm(b.get("weight_kg"), b.get("reps")) for _, b, _, _ in rows]
        trend = ""
        known = [x for x in e if x]
        if len(known) >= 2:
            delta = round(known[-1] - known[0], 1)
            trend = " - e1RM trend: %s -> %s (%s%s)" % (fmt(known[0]), fmt(known[-1]), "+" if delta >= 0 else "", fmt(delta))
        L += ["### %s (%d sessions)%s" % (name, len(rows), trend), "",
              "| Date | Best set | e1RM | Sets | Volume |", "|---|---|---|---|---|"]
        for (d, b, n, vol), x in zip(rows, e):
            L.append("| %s | %s | %s | %d | %s |" % (d, fmt_set(b), fmt(x), n, fmt(round(vol))))
        L.append("")

    L += ["## Session log (newest first)", ""]
    for s in reversed(sessions):
        meta = [m for m in (
            s.get("title"),
            s.get("duration_min") and "%s min" % fmt(s["duration_min"]),
            s.get("bodyweight_kg") and "BW %s kg" % fmt(s["bodyweight_kg"]),
            s.get("energy") and "energy %s/5" % fmt(s["energy"]),
        ) if m]
        L.append("### %s%s" % (s["date"], " - " + ", ".join(meta) if meta else ""))
        if s.get("notes"):
            L.append("_%s_" % s["notes"])
        for ex in s["exercises"]:
            line = "- %s: %s" % (ex["name"], ", ".join(fmt_set(st) for st in ex["sets"]) or "(no sets)")
            rests = [st["rest_s"] for st in ex["sets"] if st.get("rest_s")]
            if rests:
                line += " (rest avg %ds, %s)" % (round(sum(rests) / len(rests)), "/".join("%d" % r for r in rests))
            if ex.get("notes"):
                line += " - %s" % ex["notes"]
            L.append(line)
        L.append("")
    return "\n".join(L)


if __name__ == "__main__":
    print(build(os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")))
