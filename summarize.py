#!/usr/bin/python3
"""Builds data/SUMMARY.md: a compact digest of all training data for Claude.

Run standalone to print it: /usr/bin/python3 summarize.py
"""
import json
import os
from collections import OrderedDict, defaultdict
from datetime import date, timedelta

import goal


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


def ordinal(n):
    return "%d%s" % (n, "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th"))


def order_notes(exercises):
    """Per exercise, how the real order differed from the plan, from planned_pos and set done_at times.

    "done 3rd, planned 1st" when the exercise moved relative to the other planned ones (so a
    skipped exercise doesn't flag everything after it), "added, done 4th" for one added on the
    day, and "alternated with X" when the sets of two exercises overlap in time (a pair).
    """
    spans = {}
    for i, ex in enumerate(exercises):
        ts = sorted(st["done_at"] for st in ex["sets"] if st.get("done_at"))
        if ts:
            spans[i] = (ts[0], ts[-1])
    notes = {i: [] for i in range(len(exercises))}
    by_time = sorted(spans, key=lambda i: spans[i][0])
    planned = [i for i in by_time if exercises[i].get("planned_pos")]
    by_plan = sorted(planned, key=lambda i: exercises[i]["planned_pos"])
    for i in by_time:
        if i not in planned:
            notes[i].append("added, done %s" % ordinal(by_time.index(i) + 1))
        elif planned.index(i) != by_plan.index(i):
            notes[i].append("done %s, planned %s" % (ordinal(by_time.index(i) + 1), ordinal(exercises[i]["planned_pos"])))
        pair = [exercises[j]["name"] for j in by_time
                if j != i and spans[j][0] < spans[i][1] and spans[i][0] < spans[j][1]]
        if pair:
            notes[i].append("alternated with " + ", ".join(pair))
    return notes


def load_daily(path):
    return json.load(open(path)) if os.path.exists(path) else {}


def bodyweight_section(data_dir):
    """Weekly averages of weight, body fat and lean mass sent from Apple Health
    (data/bodyweight.json and data/bodyfat.json)."""
    avg = lambda xs: round(sum(xs) / len(xs), 1) if xs else None
    try:
        bw = load_daily(os.path.join(data_dir, "bodyweight.json"))
        bf = load_daily(os.path.join(data_dir, "bodyfat.json"))
        weeks = OrderedDict()
        for d in sorted(set(bw) | set(bf)):
            w = weeks.setdefault(week_start(date.fromisoformat(d)), {"kg": [], "pct": [], "lean": []})
            kg, pct = (bw.get(d) or {}).get("kg"), (bf.get(d) or {}).get("pct")
            if kg is not None:
                w["kg"].append(float(kg))
            if pct is not None:
                w["pct"].append(float(pct))
            if kg is not None and pct is not None:
                w["lean"].append(float(kg) * (1 - float(pct) / 100))
    except (ValueError, KeyError, TypeError, AttributeError):
        return ["## Bodyweight", "", "_data/bodyweight.json or data/bodyfat.json is invalid._", ""]
    if not weeks:
        return []
    rows, prev = [], None
    for wk, w in weeks.items():
        a = avg(w["kg"])
        row = "| %s | %d | %s | %s |" % (wk, len(w["kg"]), fmt(a), "-" if a is None or prev is None else "%+.1f" % (a - prev))
        if bf:
            row += " %s | %s |" % (fmt(avg(w["pct"])), fmt(avg(w["lean"])))
        rows.append(row)
        prev = a if a is not None else prev
    note = "One reading per day (the earliest), sent from Apple Health. Judge trends on the weekly average, not single days."
    if bf:
        note += (" Body fat comes from the scale's bioimpedance: it swings 1-2 points with hydration (a fasting day, a swim,"
                 " a late meal), so only a trend over 4+ weeks means anything, never one reading. Lean mass = weight x"
                 " (1 - body fat %) on days with both: weight flat with lean mass up is the recomposition the goal asks for.")
    L = ["## Bodyweight%s (Apple Health)" % (" and body fat" if bf else ""), "", note, ""]
    for label, rows_, key, unit in (("Weight", bw, "kg", " kg"), ("Body fat", bf, "pct", "%")):
        days = sorted(rows_)
        if days:
            L.append("- %s: first %s%s on %s, latest %s%s on %s, %d days." % (
                label, fmt(rows_[days[0]][key]), unit, days[0], fmt(rows_[days[-1]][key]), unit, days[-1], len(days)))
    L += ["", "| Week of | Weigh-ins | Average kg | Change |" + (" Body fat % | Lean mass kg |" if bf else ""),
          "|---|---|---|---|" + ("---|---|" if bf else "")]
    return L + rows[-12:] + [""]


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
        L.append("- Bodyweight on session days: %s kg (%s) -> %s kg (%s)" % (fmt(bws[0][1]), bws[0][0], fmt(bws[-1][1]), bws[-1][0]))
    L.append("")
    L += goal.summary_section(data_dir, [s["date"] for s in sessions])
    L += bodyweight_section(data_dir)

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

    L += ["## Session log (newest first)", "",
          "For sessions after 17 Nov 2026 the app timestamps every set and saves exercises in the order they were done, so a changed "
          "order (machine taken) or a pair shows as (done 3rd, planned 1st) or (alternated with X). Older sessions "
          "are in plan order; their notes say when the order changed.", ""]
    for s in reversed(sessions):
        stamps = sorted(st["done_at"] for ex in s["exercises"] for st in ex["sets"] if st.get("done_at"))
        meta = [m for m in (
            s.get("title"),
            s.get("duration_min") and "%s min" % fmt(s["duration_min"]),
            stamps and "first set %s" % stamps[0][11:16],
            s.get("bodyweight_kg") and "BW %s kg" % fmt(s["bodyweight_kg"]),
            s.get("energy") and "energy %s/5" % fmt(s["energy"]),
        ) if m]
        L.append("### %s%s" % (s["date"], " - " + ", ".join(meta) if meta else ""))
        if s.get("notes"):
            L.append("_%s_" % s["notes"])
        order = order_notes(s["exercises"])
        for i, ex in enumerate(s["exercises"]):
            name = ex["name"] + (" (%s)" % "; ".join(order[i]) if order[i] else "")
            line = "- %s: %s" % (name, ", ".join(fmt_set(st) for st in ex["sets"]) or "(no sets)")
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
