"""Yearly gym goal: how many days in the gym in 12 months, and whether JP is on pace.

data/goal.json: {"target": 130, "start": "2026-09-14", "days": [1, 3, 4]}
  start  first day of the 12 months
  days   usual gym days, Monday = 0 (used for the gym-day reminder)
Two sessions on one date count as one visit.
"""
import json
import os
from datetime import date, timedelta

DEFAULT_DAYS = [1, 3, 4]
RECENT_DAYS = 28


def load(data_dir):
    try:
        with open(os.path.join(data_dir, "goal.json")) as f:
            g = json.load(f)
        return clean(g)
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def clean(raw):
    """Validate a goal from the UI or the file."""
    if not isinstance(raw, dict):
        raise ValueError("goal must be an object")
    target = int(raw.get("target") or 0)
    if not 1 <= target <= 366:
        raise ValueError("The goal must be between 1 and 366 visits")
    start = date.fromisoformat(str(raw.get("start", "")))
    days = raw.get("days", DEFAULT_DAYS)
    if not isinstance(days, list) or not all(type(d) is int and 0 <= d <= 6 for d in days):
        raise ValueError("days must be a list of 0-6")
    return {"target": target, "start": start.isoformat(), "days": sorted(set(days))}


def year_after(d):
    try:
        return d.replace(year=d.year + 1)
    except ValueError:  # 29 February
        return date(d.year + 1, 3, 1)


def progress(goal, session_dates, today=None):
    """Everything the UI, the notifications and the summary say about the goal."""
    today = today or date.today()
    start = date.fromisoformat(goal["start"])
    end = year_after(start)  # exclusive
    total = (end - start).days
    visits = sorted({d for d in (date.fromisoformat(s) for s in session_dates) if start <= d < end and d <= today})
    done, target = len(visits), goal["target"]
    # Today only counts towards the expected number once it is over, so the
    # morning of a gym day never reads as a missed session.
    elapsed = max(0, min(total, (today - start).days))
    expected = target * elapsed // total  # whole visits due by now
    diff = done - expected
    left_days = (end - max(today, start)).days if today < end else 0
    remaining = max(0, target - done)
    needed = remaining / (left_days / 7) if left_days else None
    recent_span = min(RECENT_DAYS, elapsed)
    recent = None
    if recent_span >= 7:
        since = today - timedelta(days=recent_span)
        recent = sum(1 for d in visits if since <= d < today) / (recent_span / 7)
    if done >= target:
        status = "done"
    elif today < start:
        status = "upcoming"
    elif today >= end:
        status = "ended"
    elif diff <= -1:
        status = "behind"
    elif diff >= 1:
        status = "ahead"
    else:
        status = "on_pace"
    return {
        "target": target, "start": goal["start"], "end": (end - timedelta(days=1)).isoformat(),
        "days": goal["days"], "today": today.isoformat(), "status": status, "done": done,
        "expected": expected, "gap": abs(diff), "remaining": remaining,
        "days_left": left_days, "total_days": total,
        "planned_per_week": round(target / (total / 7), 1),
        "needed_per_week": round(needed, 1) if needed is not None else None,
        "recent_per_week": round(recent, 1) if recent is not None else None,
        "projected": min(total, round(done + recent * left_days / 7)) if recent is not None else None,
        "visits": [d.isoformat() for d in visits],
    }


def headline(p):
    n = p["gap"]
    s = "" if n == 1 else "s"
    return {"done": "Goal reached", "upcoming": "Starts %s" % p["start"], "ended": "Year finished",
            "behind": "%d visit%s behind" % (n, s), "ahead": "%d visit%s ahead" % (n, s),
            "on_pace": "On pace"}[p["status"]]


def advice(p):
    """One sentence: the count, and what it takes from here."""
    text = "%d of %d visits." % (p["done"], p["target"])
    if p["status"] in ("behind", "ahead", "on_pace"):
        if p["needed_per_week"] > 7:
            return text + " The target is out of reach from here. Set a new one in the app."
        text += " %.1f a week from here gets you there." % p["needed_per_week"]
    return text


def summary_section(data_dir, session_dates):
    g = load(data_dir)
    if not g:
        return []
    p = progress(g, session_dates)
    L = ["## Yearly gym goal", "", "- %d visits from %s to %s (%.1f a week)" % (p["target"], p["start"], p["end"], p["planned_per_week"]),
         "- As of %s: %s. %s Even pace would be %d by now." % (p["today"], headline(p), advice(p), p["expected"])]
    if p["recent_per_week"] is not None:
        L.append("- Last 4 weeks: %.1f a week, which would end the year at %d" % (p["recent_per_week"], p["projected"]))
    return L + [""]
