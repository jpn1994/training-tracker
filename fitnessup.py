#!/usr/bin/python3
"""How busy the gym is, and when JP enters it, read from Fitness UP (the member website and the phone app's agenda).

The site shows, per hour, how many members were in the gym (it comes from entries, not from class bookings).
It only remembers about 24 hours, so the counts are saved in data/busy.json:
  {"updated": "2026-12-23T15:45:00", "days": {"2026-12-23": {"07": 19, "08": 32}}}

JP's own entries are used to start the session (server.py, watch_visits) and kept in data/visits.json:
  {"2026-01-15": {"in": "18:02:00", "out": "19:01:00"}}

Read only: the only requests are the sign-in, the hourly counts and JP's entries. It never books or changes anything.
The sign-in is kept in the Mac's Keychain; the 30-day key it gives is held in memory only.

Set up (once, on the Mac):   /usr/bin/python3 fitnessup.py setup
Forget the sign-in:          /usr/bin/python3 fitnessup.py forget
"""
import getpass
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta

API = "https://fitnessupapp.onvirtualgym.com/makeRequest.php?uri="
AGENDA = ("https://fitnessup.onvirtualgym.com/apiTasks.php?method=getAllAppointmentsByClientByPageOrDate&version=12"
          "&fk_numSocio=%s&dataInicio=%s&dataFim=%s&getFilters=0&filter=5,9&showTaskPrevision=0")
ENTRY, EXIT = "5", "9"  # kinds of agenda items
ROOM = 4   # "Sala de Exercício"
EVERY_MIN = 15
OPEN_HOURS = (7, 23)  # when to ask; the site gives the real opening hours
MEMORY_H = 22  # the site forgets entries after 24 h, which makes older hours look empty
USUAL_DAYS = 56  # "usual" is the average of the same weekday over the last 8 weeks
USUAL_MIN = 2
SERVICE = "training-fitnessup"
ACCOUNT = "member"


class Rejected(Exception):
    """Fitness UP refused the username or password."""


class Expired(Exception):
    """The key no longer works; sign in again."""


# ---------- Keychain ----------

def load_login():
    r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", SERVICE, "-a", ACCOUNT, "-w"],
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20)
    try:
        d = json.loads(r.stdout.decode())
        return d["username"], d["password"]
    except (ValueError, KeyError, TypeError):
        return None


def store_login(username, password):
    # Sent through stdin as hex, so the password never appears in the list of running programs.
    secret = json.dumps({"username": username, "password": password}).encode().hex()
    cmd = 'add-generic-password -U -s "%s" -a "%s" -X %s\n' % (SERVICE, ACCOUNT, secret)
    subprocess.run(["/usr/bin/security", "-i"], input=cmd.encode(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    if load_login() != (username, password):
        raise RuntimeError("The Keychain didn't save the sign-in. Run this on the Mac itself, while signed in to it.")


# ---------- Fitness UP ----------

def request(uri, token=None, body=None):
    headers = {"Content-Type": "application/json", "Accept-Language": "pt_PT", "User-Agent": "Mozilla/5.0"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(uri if uri.startswith("https://") else API + uri, headers=headers, data=None if body is None else json.dumps(body).encode())
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.loads(r.read().decode())
    if not isinstance(d, dict):
        raise ValueError("unexpected answer")
    return d


def sign_in(username, password):
    """(key, member number)"""
    d = request("ClientLogin", body={"username": username, "password": password})
    if not d.get("token"):
        raise Rejected("Fitness UP didn't accept the username or password")
    return d["token"], str(d["loginUserClient"][0]["numSocio"])


def load_gym(data_dir):
    """The club's number, kept in data/ because the code is public. None when it isn't set."""
    try:
        with open(os.path.join(data_dir, "fitnessup.json")) as f:
            return int(json.load(f)["gym"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def fetch_day(token, member, day, gym):
    """{"07": 19, ...} for one day. Empty when the gym is closed."""
    d = request("GetRoomDivision/%s/%s/%s/%d/%d" % (member, day, day, ROOM, gym), token)
    if not isinstance(d.get("getRoomBlocks"), list):
        raise Expired()
    out = {}
    for b in d["getRoomBlocks"]:
        title = str(b.get("title", "")).strip()
        if title.isdigit() and str(b.get("start", "")).startswith(day):
            out[b["start"][11:13]] = int(title)
    return out


def fetch_visit(token, member, day):
    """{"in": "18:02:00", "out": "19:01:00"} for one day; "out" is missing while inside, {} without an entry."""
    d = request(AGENDA % (member, day, day), token)
    if d.get("successGetAllAppointmentsByClientByPageOrDate") != 1:
        raise Expired()
    rows = d.get("getAllAppointmentsByClientByPageOrDate") or []  # left out when the day is empty
    times = {k: sorted(str(r.get("hora")) for r in rows if str(r.get("type")) == k and r.get("data") == day) for k in (ENTRY, EXIT)}
    if not times[ENTRY]:
        return {}
    out = [t for t in times[EXIT] if t > times[ENTRY][-1]]  # gone in again after leaving: still inside
    return dict({"in": times[ENTRY][0]}, **({"out": out[-1]} if out else {}))


# ---------- Saved counts ----------

def merge(days, day, counts, now):
    """Keep the hours that have started and that the site still remembers. Counts only grow, so the highest is final."""
    old = days.get(day, {})
    for hour, n in counts.items():
        start = datetime.strptime(day + " " + hour, "%Y-%m-%d %H")
        if now - timedelta(hours=MEMORY_H) <= start <= now:
            old[hour] = max(n, old.get(hour, 0))
    if old:
        days[day] = dict(sorted(old.items()))


def usual(days, day):
    """Average per hour on that weekday, from the weeks before `day`."""
    d0, hours = datetime.strptime(day, "%Y-%m-%d").date(), {}
    for iso, counts in days.items():
        d = datetime.strptime(iso, "%Y-%m-%d").date()
        if d.weekday() == d0.weekday() and 0 < (d0 - d).days <= USUAL_DAYS:
            for h, n in counts.items():
                hours.setdefault(h, []).append(n)
    return {h: int(sum(v) / len(v) + .5) for h, v in sorted(hours.items()) if len(v) >= USUAL_MIN}


class Busy:
    def __init__(self, data_dir):
        self.dir, self.path = data_dir, os.path.join(data_dir, "busy.json")
        self.key = self.refused = None  # (key, member number); the sign-in that was turned down
        self.configured, self.error = False, ""
        self.pause_until = 0
        self.lock = threading.Lock()  # counts and entries share the key

    def load(self):
        try:
            with open(self.path) as f:
                d = json.load(f)
            return d if isinstance(d.get("days"), dict) else {"days": {}}
        except (OSError, ValueError, AttributeError):
            return {"days": {}}

    def ask(self, fn):
        """fn(key, member number), signing in when needed. None when there is no usable sign-in."""
        with self.lock:
            login = load_login()
            self.configured = bool(login)
            if not login:
                self.key, self.error = None, ""
                return None
            if login == self.refused:  # don't keep trying a wrong password: that could lock the account
                return None
            if time.time() < self.pause_until:
                raise ValueError("waiting before trying again")
            for attempt in (1, 2):
                try:
                    if not self.key:
                        self.key = sign_in(*login)
                    return fn(*self.key)
                except Rejected:
                    self.refused = login
                    self.error = "Fitness UP didn't accept the sign-in. Run the setup again on the Mac."
                    raise
                except Expired:
                    self.key = None
            self.pause_until = time.time() + 3600  # a new key is refused too: their site changed, so don't keep signing in
            raise ValueError("no data in the answer")

    def visit(self, day):
        return self.ask(lambda key, member: fetch_visit(key, member, day))

    def collect(self, now=None):
        now, gym = now or datetime.now(), load_gym(self.dir)
        if gym is None:
            return False
        saved = self.load()
        today, before = now.strftime("%Y-%m-%d"), (now - timedelta(days=1)).strftime("%Y-%m-%d")
        # The first time each day, also finish yesterday's last hours.
        wanted = [today] if (saved.get("updated") or "").startswith(today) else [before, today]
        got = self.ask(lambda key, member: [(d, fetch_day(key, member, d, gym)) for d in wanted])
        if got is None:
            return False
        for d, counts in got:
            merge(saved["days"], d, counts, now)
        saved = {"updated": now.isoformat(timespec="seconds"), "days": dict(sorted(saved["days"].items()))}
        with open(self.path + ".tmp", "w") as f:
            json.dump(saved, f, indent=1)
        os.replace(self.path + ".tmp", self.path)
        self.error = ""
        return True

    def run(self):
        while True:
            now = datetime.now()
            if OPEN_HOURS[0] <= now.hour <= OPEN_HOURS[1]:
                try:
                    self.collect(now)
                except Rejected:
                    pass  # ask() has set the message
                except Exception as e:  # offline, or their site changed: try again next time
                    self.error = "Couldn't read the counts from Fitness UP."
                    sys.stderr.write("busy: %s\n" % type(e).__name__)
          
            time.sleep(60 * (EVERY_MIN - datetime.now().minute % EVERY_MIN) - datetime.now().second + 5)

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()

    def info(self, now=None):
        now = now or datetime.now()
        d, today = self.load(), now.strftime("%Y-%m-%d")
        return {"configured": self.configured, "error": self.error, "updated": d.get("updated"), "date": today,
                "hour": now.strftime("%H"), "today": d["days"].get(today, {}), "usual": usual(d["days"], today)}


def main(argv):
    if argv == ["forget"]:
        subprocess.run(["/usr/bin/security", "delete-generic-password", "-s", SERVICE, "-a", ACCOUNT],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return print("The Fitness UP sign-in was removed from the Keychain.")
    if argv != ["setup"]:
        return print(__doc__)
    print("Sign in with the same details as in the Fitness UP app. They are saved in this Mac's Keychain.")
    username = input("Username: ").strip()
    password = getpass.getpass("Password (nothing shows while you type): ")
    if not username or not password:
        return print("Nothing entered, so nothing was saved.")
    try:
        sign_in(username, password)
    except Rejected as e:
        return print("%s. Nothing was saved." % e)
    except (OSError, ValueError, KeyError, IndexError):
        return print("Couldn't reach Fitness UP. Nothing was saved; try again in a minute.")
    store_login(username, password)
    print("Done. The counts appear in the app within %d minutes while the gym is open." % EVERY_MIN)


if __name__ == "__main__":
    main(sys.argv[1:])
