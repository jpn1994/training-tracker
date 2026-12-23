"""Run: /usr/bin/python3 -m unittest discover tests"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fitnessup
import goal
import notify
import server
import webpush as wp

RFC = {  # RFC 8291, section 5
    "private": "yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw",
    "p256dh": "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
    "auth": "BTBZMqHH6r4Tts7J_aSIgg", "salt": "DGv6ra1nlYgDCS1FRnbzlw",
    "body": "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_"
            "yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"}
SUB = {"endpoint": "https://web.push.apple.com/abc", "keys": {"p256dh": RFC["p256dh"], "auth": RFC["auth"]}}


class Push(unittest.TestCase):
    def test_encrypt_matches_rfc_example(self):
        d = int.from_bytes(wp.unb64(RFC["private"]), "big")
        body = wp.encrypt(b"When I grow up, I want to be a watermelon", wp.unb64(RFC["p256dh"]), wp.unb64(RFC["auth"]),
                          (d, wp._encode(wp._mul(d, wp.G))), wp.unb64(RFC["salt"]))
        self.assertEqual(wp.b64(body), RFC["body"])

    def test_openssl_accepts_signature(self):
        d, pub = wp.new_key()
        sig = wp.sign(d, b"hello")

        def der_int(b):
            b = b.lstrip(b"\0")
            b = (b"\0" if b[0] & 0x80 else b"") + b
            return b"\x02" + bytes([len(b)]) + b
        body = der_int(sig[:32]) + der_int(sig[32:])
        spki = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200") + pub
        with tempfile.TemporaryDirectory() as t:
            for name, data in (("sig", b"\x30" + bytes([len(body)]) + body), ("pub", spki), ("msg", b"hello")):
                with open(os.path.join(t, name), "wb") as f:
                    f.write(data)
            subprocess.run(["openssl", "pkey", "-pubin", "-inform", "DER", "-in", "pub", "-out", "pem"], cwd=t, check=True)
            out = subprocess.run(["openssl", "dgst", "-sha256", "-verify", "pem", "-signature", "sig", "msg"], cwd=t, stdout=subprocess.PIPE)
        self.assertIn(b"Verified OK", out.stdout)

    def test_only_push_services_allowed(self):
        wp.check_subscription(SUB)
        for url in ("http://web.push.apple.com/a", "https://localhost/a", "https://evilpush.apple.com.example.com/", "https://xpush.apple.com/"):
            with self.assertRaises(ValueError):
                wp.check_subscription(dict(SUB, endpoint=url))


class Goal(unittest.TestCase):
    def at(self, target, visits, today, start="2026-01-01"):
        return goal.progress(goal.clean({"target": target, "start": start}), visits, today)

    def test_status(self):
        days = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(60)]
        t = date(2026, 5, 27)  # 146 of 365 days gone: 40%
        self.assertEqual(self.at(100, days[:40], t)["status"], "on_pace")
        self.assertEqual((self.at(100, days[:37], t)["status"], self.at(100, days[:37], t)["gap"]), ("behind", 3))
        self.assertEqual(self.at(100, days[:42], t)["status"], "ahead")
        self.assertEqual(self.at(50, days, t)["status"], "done")
        self.assertEqual(self.at(100, days[:40], date(2027, 1, 1))["status"], "ended")

    def test_start_day_and_future(self):
        p = self.at(100, [], date(2026, 1, 1))
        self.assertEqual((p["status"], p["expected"], p["projected"]), ("on_pace", 0, None))
        self.assertEqual(self.at(100, [], date(2025, 12, 1))["status"], "upcoming")

    def test_counts_days_inside_the_year_once(self):
        p = self.at(100, ["2025-12-31", "2026-01-02", "2026-01-02", "2027-01-01"], date(2026, 2, 1))
        self.assertEqual(p["done"], 1)

    def test_bad_goals(self):
        for g in (None, {}, {"target": 0, "start": "2026-01-01"}, {"target": 10, "start": "x"},
                  {"target": 10, "start": "2026-01-01", "days": [9]}):
            with self.assertRaises(ValueError):
                goal.clean(g)
        self.assertEqual(goal.year_after(date(2028, 2, 29)), date(2029, 3, 1))


class Reminders(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.mkdir(os.path.join(self.tmp.name, "sessions"))
        self.write("goal.json", {"target": 130, "start": "2026-09-14", "days": [1, 3, 4]})
        self.n = notify.Notifier(self.tmp.name)
        self.n.subscribe(SUB)
        self.sent = []
        self.n.send = lambda title, body, *a, **k: (self.sent.append(title), (1, ""))[1]

    def write(self, name, obj):
        with open(os.path.join(self.tmp.name, name), "w") as f:
            json.dump(obj, f)

    def test_gym_day_once_and_only_in_window(self):
        self.write("next.json", {"for_date": "2026-12-24", "title": "Legs & core (session 28)"})
        for hh, mm in ((6, 59), (7, 0), (7, 1), (9, 0)):
            self.n.tick(datetime(2026, 12, 24, hh, mm))
        self.assertEqual(self.sent, ["Gym day: Legs & core"])

    def test_not_after_training_or_on_other_days(self):
        self.write("sessions/2026-12-24.json", {})
        self.n.tick(datetime(2026, 12, 24, 7, 5))
        self.n.tick(datetime(2026, 12, 23, 7, 5))
        self.assertEqual(self.sent, [])

    def test_weekly(self):
        self.n.tick(datetime(2026, 12, 27, 19, 0))
        self.assertEqual(self.sent, ["37 visits behind"])

    def test_retry_when_delivery_fails(self):
        self.n.send = lambda *a, **k: (0, "offline")
        self.n.tick(datetime(2026, 12, 24, 7, 0))
        self.assertEqual(len(self.n.due(datetime(2026, 12, 24, 7, 1))), 1)

    def test_settings_and_file_mode(self):
        with self.assertRaises(ValueError):
            self.n.update_settings({"gym_day_time": "99:00"})
        self.n.update_settings({"gym_day": False})
        self.n.tick(datetime(2026, 12, 24, 7, 5))
        self.assertEqual(self.sent, [])
        self.assertEqual(os.stat(self.n.path).st_mode & 0o777, 0o600)


class Replan(unittest.TestCase):
    """Server functions on a temporary data folder, with Claude replaced by a function."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = self.tmp.name
        for k, v in {"ROOT": t, "DATA": t + "/data", "SESSIONS": t + "/data/sessions", "ANALYSES": t + "/data/analyses", "CURRENT": t + "/data/current.json",
                     "NEXT": t + "/data/next.json", "PLANS": t + "/data/plans", "LOGS": t + "/logs", "GOAL": t + "/data/goal.json",
                     "VISITS": t + "/data/visits.json", "REPLAN": t + "/data/replan.json"}.items():
            p = unittest.mock.patch.object(server, k, v)
            p.start()
            self.addCleanup(p.stop)
        for d in (server.SESSIONS, server.PLANS, server.LOGS, t + "/prompts"):
            os.makedirs(d)
        with open(t + "/prompts/replan.md", "w") as f:
            f.write("{today}|{missed}|{last}|{dates}|{files}")
        self.today = date.today()
        # Every day is a gym day here, so the test works on any weekday.
        server.write_json(server.GOAL, {"target": 100, "start": "2026-01-01", "days": list(range(7))})
        last = (self.today - timedelta(days=3)).isoformat()
        server.write_json(server.SESSIONS + "/%s.json" % last, {"id": last, "date": last, "title": "Full body", "exercises": []})
        server.write_json(server.NEXT, self.plan(self.today - timedelta(days=2)))
        server.write_json(server.PLANS + "/2026-01-01.json", self.plan(date(2026, 1, 1)))

    def plan(self, d):
        return {"for_date": d.isoformat(), "title": "Plan", "exercises": [{"name": "Leg Press", "sets": []}]}

    def claude(self, write):
        def run(prompt, log):
            for line in prompt.split("|")[-1].splitlines():
                path, day = line[3:].split("` for ")
                write(os.path.join(self.tmp.name, path), date.fromisoformat(day))
        return unittest.mock.patch.object(server, "run_claude", run)

    def test_success_writes_the_week_once(self):
        with self.claude(lambda p, d: server.write_json(p, self.plan(d))):
            server.run_replan()
        self.assertEqual(server.replan_job, {"status": "idle"})
        self.assertEqual(server.read_json(server.NEXT)["for_date"], self.today.isoformat())
        queued = [n for n in os.listdir(server.PLANS) if n.endswith(".json")]
        self.assertEqual(len(queued), 6 - self.today.weekday())
        self.assertEqual(os.listdir(server.PLANS + "/old"), ["2026-01-01.json"])
        self.assertEqual(server.pending_misses(self.today)[0], [])
        self.assertEqual(len(server.pending_misses(self.today, skip_today=True)[0]), 3)

    def test_failure_puts_everything_back(self):
        def bad(p, d):
            with open(p, "w") as f:
                f.write("{")
        before = open(server.NEXT).read()
        with self.claude(bad):
            server.run_replan()
        self.assertEqual(server.replan_job["status"], "failed")
        self.assertEqual(open(server.NEXT).read(), before)
        self.assertEqual(os.listdir(server.PLANS), ["2026-01-01.json"])
        self.assertTrue(server.pending_misses(self.today)[0])

    def test_nothing_during_a_session(self):
        server.write_json(server.CURRENT, {})
        with self.claude(lambda p, d: self.fail("ran")):
            server.run_replan()

    def test_dates(self):
        d = date
        self.assertEqual(server.missed_days([1, 3, 4], "2026-12-04", d(2026, 12, 11)), [d(2026, 12, 8), d(2026, 12, 10)])
        self.assertEqual(server.missed_days([1, 3, 4], "2026-12-04", d(2026, 12, 11), handled="2026-12-08"), [d(2026, 12, 10)])
        self.assertEqual(server.days_to_plan([1, 3, 4], d(2026, 12, 23)), [d(2026, 12, 24), d(2026, 12, 25)])
        self.assertEqual(server.days_to_plan([1, 3, 4], d(2026, 12, 26)), [d(2026, 12, 29), d(2026, 12, 31), d(2027, 1, 1)])

    def test_arrival(self):
        now = datetime.now()
        self.assertTrue(server.arrive(now)[0])
        cur = server.read_json(server.CURRENT)
        self.assertEqual((cur["date"], cur["title"], cur["exercises"][0]["plan_pos"]), (self.today.isoformat(), "Plan", 1))
        self.assertFalse(server.arrive(now)[0])  # already in progress
        self.assertFalse(server.discard_false_start(now + timedelta(minutes=119)))
        cur["exercises"][0]["sets"] = [{"done": True}]
        server.write_json(server.CURRENT, cur)
        self.assertFalse(server.discard_false_start(now + timedelta(hours=9)))  # really used
        cur["exercises"][0]["sets"] = [{"done": False}]
        server.write_json(server.CURRENT, cur)
        self.assertTrue(server.discard_false_start(now + timedelta(minutes=121)))
        self.assertFalse(os.path.exists(server.CURRENT))
        server.write_json(server.CURRENT, {"started_at": 0, "exercises": []})
        self.assertFalse(server.discard_false_start(now))  # started by hand: never removed
        os.remove(server.CURRENT)
        server.write_json(server.GOAL, {"target": 100, "start": "2026-01-01", "days": [(now.weekday() + 1) % 7]})
        self.assertFalse(server.arrive(now)[0])  # not a gym day
        server.write_json(server.GOAL, {"target": 100, "start": "2026-01-01", "days": [now.weekday()]})
        server.write_json(server.SESSIONS + "/%s.json" % self.today, {"id": self.today.isoformat(), "date": self.today.isoformat()})
        self.assertFalse(server.arrive(now)[0])  # already trained


    def test_gym_entry_starts_session(self):
        now = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
        server.write_json(server.GOAL, {"target": 100, "start": "2026-01-01", "days": [(now.weekday() + 1) % 7]})  # not a gym day
        visit, sent = {}, []
        with unittest.mock.patch.object(server.busy, "visit", lambda day: visit), unittest.mock.patch.object(server, "announce", sent.append):
            self.assertFalse(server.check_visit(now))
            visit = {"in": "11:58:30"}
            self.assertTrue(server.check_visit(now))
            self.assertEqual(server.read_json(server.CURRENT)["started_at"], int((now - timedelta(seconds=90)).timestamp() * 1000))
            os.remove(server.CURRENT)  # discarded by JP
            self.assertFalse(server.check_visit(now))
            visit = {"in": "11:58:30", "out": "12:50:00"}
            self.assertFalse(server.check_visit(now))
            self.assertEqual(server.read_json(server.VISITS), {now.date().isoformat(): visit})
            os.remove(server.VISITS)
            visit = {"in": "09:00:00"}  # seen too late
            self.assertFalse(server.check_visit(now))
        self.assertEqual((len(sent), os.path.exists(server.CURRENT)), (1, False))


class Busy(unittest.TestCase):
    NOW = datetime(2026, 12, 23, 15, 50)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.busy, self.calls, self.login, self.good = fitnessup.Busy(self.tmp.name), [], ("me", "pw"), {"k1"}
        for name, fake in (("load_login", lambda: self.login), ("request", self.request)):
            p = unittest.mock.patch.object(fitnessup, name, fake)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        with open(os.path.join(self.tmp.name, "fitnessup.json"), "w") as f:
            f.write('{"gym": 1}')

    def request(self, uri, token=None, body=None):
        self.calls.append(uri.split("/")[0])
        if uri == "ClientLogin":
            return {"token": sorted(self.good)[0], "loginUserClient": [{"numSocio": 5}]} if body["password"] == "pw" else {"message": "no"}
        if token not in self.good:
            return {"status": 110}
        day = uri.split("/")[2]
        counts = {"2026-12-22": {"07": 0, "17": 29, "18": 43}, "2026-12-23": {"07": 19, "15": 17, "16": 6}}[day]
        return {"getRoomBlocks": [{"start": "%s %s:00:00" % (day, h), "title": str(n)} for h, n in counts.items()]}

    def test_collect(self):
        self.assertTrue(self.busy.collect(self.NOW))
        # The site forgets hours after a day, so yesterday 07:00 and 17:00 are left out; today 16:00 hasn't started.
        self.assertEqual(self.busy.load()["days"], {"2026-12-22": {"18": 43}, "2026-12-23": {"07": 19, "15": 17}})
        self.busy.collect(self.NOW)
        self.assertEqual(self.calls, ["ClientLogin"] + ["GetRoomDivision"] * 3)  # one sign-in; yesterday only once
        self.good = {"k2"}  # the key expired
        self.assertTrue(self.busy.collect(self.NOW))
        self.assertEqual(self.calls[-3:], ["GetRoomDivision", "ClientLogin", "GetRoomDivision"])
        self.assertEqual(self.busy.info(self.NOW)["today"]["15"], 17)

    def test_wrong_password_is_tried_once(self):
        self.login = ("me", "bad")
        with self.assertRaises(fitnessup.Rejected):
            self.busy.collect(self.NOW)
        self.assertFalse(self.busy.collect(self.NOW))
        self.assertEqual(self.calls, ["ClientLogin"])
        self.login = ("me", "pw")
        self.assertTrue(self.busy.collect(self.NOW))
        self.login = None
        self.assertFalse(self.busy.collect(self.NOW))

    def test_visit(self):
        row = lambda kind, hora: {"type": kind, "hora": hora, "data": "2026-12-04"}
        for rows, want in (([], {}), ([row("5", "18:02:00")], {"in": "18:02:00"}),
                           ([row("9", "19:01:00"), row("5", "18:02:00")], {"in": "18:02:00", "out": "19:01:00"}),
                           ([row("5", "19:10:00"), row("9", "19:01:00"), row("5", "18:02:00")], {"in": "18:02:00"})):
            with unittest.mock.patch.object(fitnessup, "request", lambda *a: dict({"successGetAllAppointmentsByClientByPageOrDate": 1}, **({"getAllAppointmentsByClientByPageOrDate": rows} if rows else {}))):
                self.assertEqual(fitnessup.fetch_visit("k", "5", "2026-12-04"), want)

    def test_site_change_does_not_keep_signing_in(self):
        self.good = {"k1"}
        with unittest.mock.patch.object(fitnessup, "fetch_day", side_effect=fitnessup.Expired):
            for _ in range(3):
                with self.assertRaises(ValueError):
                    self.busy.collect(self.NOW)
        self.assertEqual(self.calls, ["ClientLogin"] * 2)

    def test_usual(self):
        days = {"2026-12-15": {"07": 20}, "2026-12-08": {"07": 31, "08": 9}, "2026-12-16": {"07": 90}, "2026-12-22": {"07": 1}}
        self.assertEqual(fitnessup.usual(days, "2026-12-22"), {"07": 26})


if __name__ == "__main__":
    unittest.main()
