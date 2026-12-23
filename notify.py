"""Notifications: who gets them, which ones are on, and when they go out.

data/push.json holds the server's push key, the subscribed devices, the settings and what was
already sent. It is private: keep it out of git (data/ is ignored).
"""
import json
import os
import sys
import threading
import time
from datetime import date, datetime, timedelta

import goal
import webpush

# The push services want a contact address in every request; this one is generic on purpose.
SUBJECT = "mailto:training-tracker@example.com"
DEFAULTS = {"gym_day": True, "gym_day_time": "07:00", "weekly": True, "weekly_time": "19:00", "review": True, "rest": True}
LATE_MIN = 90  # after the computer slept through the time, still send within this many minutes
WEEKLY_DAY = 6  # Sunday


class Notifier:
    def __init__(self, data_dir):
        self.data = data_dir
        self.path = os.path.join(data_dir, "push.json")
        self.lock = threading.RLock()
        self.rest_timer = None
        self.state = {}
        try:
            with open(self.path) as f:
                self.state = json.load(f)
        except FileNotFoundError:
            pass
        if "private" not in self.state:
            d, pub = webpush.new_key()
            self.state = {"private": "%064x" % d, "public": webpush.b64(pub), "devices": [], "settings": {}, "sent": {}}
            self.save()

    def save(self):
        tmp = self.path + ".tmp"
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            json.dump(self.state, f, indent=2)
        os.replace(tmp, self.path)

    # ---------- settings and devices ----------
    def settings(self):
        return dict(DEFAULTS, **self.state.get("settings", {}))

    def info(self):
        with self.lock:
            return {"key": self.state["public"], "devices": len(self.state["devices"]), "settings": self.settings()}

    def update_settings(self, raw):
        new = {}
        for k, default in DEFAULTS.items():
            if k not in raw:
                continue
            if isinstance(default, bool):
                new[k] = bool(raw[k])
            else:
                new[k] = datetime.strptime(str(raw[k]), "%H:%M").strftime("%H:%M")
        with self.lock:
            self.state["settings"] = dict(self.settings(), **new)
            self.save()

    def subscribe(self, sub):
        sub = webpush.check_subscription(sub)
        with self.lock:
            others = [d for d in self.state["devices"] if d["endpoint"] != sub["endpoint"]]
            if others + [sub] != self.state["devices"]:
                self.state["devices"] = (others + [sub])[-10:]
                self.save()

    def unsubscribe(self, endpoint):
        with self.lock:
            self.state["devices"] = [d for d in self.state["devices"] if d["endpoint"] != endpoint]
            self.save()

    # ---------- sending ----------
    def send(self, title, body, tab="today", tag=None, ttl=3600, urgency="normal"):
        """Send to every device. Returns (delivered, last error)."""
        with self.lock:
            devices = list(self.state["devices"])
            d, pub = int(self.state["private"], 16), webpush.unb64(self.state["public"])
        ok, error = 0, ""
        for dev in devices:
            status, err = webpush.send(dev, {"title": title, "body": body, "tab": tab, "tag": tag or tab}, d, pub, SUBJECT, ttl, urgency)
            if 200 <= status < 300:
                ok += 1
            else:
                error = "%s %s" % (status or "no connection", err)
                sys.stderr.write("push failed: %s\n" % error)
                if status in (404, 410):  # the app was removed or notifications were turned off
                    self.unsubscribe(dev["endpoint"])
        return ok, error

    def send_async(self, *args, **kw):
        threading.Thread(target=self.send, args=args, kwargs=kw, daemon=True).start()

    def review(self, title, ok):
        if self.settings()["review"]:
            if ok:
                self.send("Your review is ready", "%s: see how it went and what's next." % title, tag="review")
            else:
                self.send("The review didn't finish", "Open the app to try again.", tag="review")

    def rest(self, seconds, body):
        """Push when the rest is over, for when the phone is locked and the page can't beep. None cancels."""
        with self.lock:
            if self.rest_timer:
                self.rest_timer.cancel()
                self.rest_timer = None
            if seconds is None or not self.settings()["rest"] or not self.state["devices"]:
                return
            self.rest_timer = threading.Timer(seconds, self.send, ("Rest over", body),
                                              {"tag": "rest", "ttl": 60, "urgency": "high"})
            self.rest_timer.daemon = True
            self.rest_timer.start()

    # ---------- reminders ----------
    def _json(self, *parts):
        try:
            with open(os.path.join(self.data, *parts)) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def due(self, now):
        """[(key, title, body, tab)] of the reminders to send at this moment."""
        st, out, today = self.settings(), [], now.date()
        dates = sorted({n[:10] for n in os.listdir(os.path.join(self.data, "sessions")) if n.endswith(".json")})
        g = goal.load(self.data)
        p = goal.progress(g, dates, today) if g else None

        def is_time(hhmm):
            at = datetime.combine(today, datetime.strptime(hhmm, "%H:%M").time())
            return at <= now < at + timedelta(minutes=LATE_MIN)

        days = g["days"] if g else goal.DEFAULT_DAYS
        if (st["gym_day"] and today.weekday() in days and is_time(st["gym_day_time"])
                and today.isoformat() not in dates and not self._json("current.json")):
            plan = self._json("next.json") or {}
            if plan.get("for_date") != today.isoformat():
                plan = self._json("plans", today.isoformat() + ".json") or plan
            title = str(plan.get("title") or "").split(" (session")[0]
            out.append(("gym_day", "Gym day" + (": " + title if title else ""),
                        "%s. %s" % (goal.headline(p), goal.advice(p)) if p else "Your plan is ready.", "today"))
        if st["weekly"] and p and today.weekday() == WEEKLY_DAY and is_time(st["weekly_time"]) and p["status"] != "upcoming":
            monday = (today - timedelta(days=6)).isoformat()
            n = sum(1 for d in dates if monday <= d <= today.isoformat())
            out.append(("weekly", goal.headline(p), "%d visit%s this week. %s" % (n, "" if n == 1 else "s", goal.advice(p)), "goal"))
        return [r for r in out if self.state["sent"].get(r[0]) != today.isoformat()]

    def tick(self, now=None):
        now = now or datetime.now()
        if not self.state["devices"]:
            return
        for key, title, body, tab in self.due(now):
            ok, _ = self.send(title, body, tab, key, ttl=4 * 3600)
            if ok:  # otherwise the next tick tries again
                with self.lock:
                    self.state["sent"][key] = now.date().isoformat()
                    self.save()

    def run(self):
        while True:
            try:
                self.tick()
            except Exception as e:  # a bad file must not stop later reminders
                sys.stderr.write("reminders: %r\n" % e)
            time.sleep(30)
