# Training tracker

JP's personal gym log. Your main job here: **read the training data and recommend changes to the training.**

## Where the data is

Start with `data/SUMMARY.md`. It is a digest of everything, rebuilt automatically on every change: profile, current program, weekly load, per-exercise progression (best set, estimated 1RM, volume) and the full session log.

Raw sources (the summary is built from these):
- `data/profile.md`: goals, experience, injuries, schedule, equipment
- `data/program.md`: the weekly split (which workout on which day) and the standing rules (rep range, progression, rest)
- `CONTEXT.md` (repo root): the full context document shared with JP's Claude.ai project, including nutrition and health tracking. When the profile, program or working weights change, update it too so JP can re-upload it.
- `data/sessions/<YYYY-MM-DD>[-n].json`: one file per finished session
- `data/next.json`: plan for the next session, which the Today tab loads. Same shape as a session (`exercises[].sets[]` with `weight_kg`, `reps`) plus `for_date`, `based_on`, `focus`.
- `data/plans/<YYYY-MM-DD>.json`: plans queued for later days, same shape as `next.json`. The server moves the file into `next.json` the first time the Today tab loads on that date, unless `next.json` is already for that date. Revise queued plans after each session, since their loads were set in advance.
- `data/analyses/<session-id>.md`: Claude's review of each finished session
- `data/bodyweight.json`: daily weigh-ins from Apple Health, `{"YYYY-MM-DD": {"kg": 78.4, "time": "07:10"}}`, one per day (the earliest). An iOS Shortcut POSTs them to `/api/bodyweight` (setup in README). Sessions without a bodyweight get the weigh-in from their day or up to 3 days before.
- `data/bodyfat.json`: daily body fat % from the same scale and Shortcut, `{"YYYY-MM-DD": {"pct": 18.5, "time": "07:10"}}`. The summary shows weekly weight, body fat % and lean mass (weight x (1 - body fat %)). Bioimpedance body fat is noisy (hydration, fasting, a swim): read only multi-week trends of the weekly average, never a single reading.
- `data/goal.json`: the yearly gym goal JP set in the Goal tab, `{"target": 130, "start": "2026-09-14", "days": [1, 3, 4]}` (12 months from `start`; `days` = usual gym days, Monday = 0, used for the gym-day reminder; if the schedule in the profile changes, change them too). Missing until JP sets one. `goal.py` works out the pace, and the summary shows it under "Yearly gym goal": use it when recommending changes, but never add sessions beyond what the profile allows just to catch up. One date = one visit.
- Swims (days in the profile) are not logged. JP almost never misses one: assume both happened every week unless JP says otherwise, and never ask for them or call them missed. (`data/swims.json` is an unused leftover.)
- `data/replan.json`: `{"handled": "YYYY-MM-DD"}`, the last missed gym day the week was replanned for. `data/plans/old/` keeps plans whose day passed.
- `data/visits.json`: JP's real entry and exit at the gym, `{"2026-01-15": {"in": "18:02:00", "out": "19:01:00"}}`, from Fitness UP since 23 Dec 2026. A new entry starts the session (`"auto": true`, any day of the week). A day here with no session means JP went but didn't log it: don't call it missed.
- `data/fitnessup.json`: `{"gym": <number>}`, JP's club. The repository is public: keep the club, real visit times and anything else from `data/` out of the code and docs.
- `data/busy.json`: members in the gym per hour at JP's club, `{"days": {"2026-12-23": {"07": 19}}}`, read from Fitness UP by `fitnessup.py` since 23 Dec 2026. A missing hour is unknown, not empty. Useful for whether pairing machines is realistic at 07:45. The sign-in is in the Mac's Keychain (`training-fitnessup`): never read it out.
- `data/push.json`: notification key, subscribed devices and settings. Private; don't read it out or edit it by hand.
- `data/current.json`: the session in progress, if JP is at the gym right now. `"auto": true` means it started by itself on arrival (gym entry seen at Fitness UP, or the iPhone calling `POST /api/arrive`), so the start time, and `duration_min`, include changing clothes; the server removes it after 2 hours if no set was done

Session JSON schema:
```json
{
  "id": "2026-09-24",            // date, plus "-2", "-3" for extra sessions that day
  "date": "2026-09-24",
  "title": "Push A",
  "duration_min": 60,             // nullable
  "bodyweight_kg": 78.5,          // nullable
  "energy": 4,                    // 1-5, nullable
  "notes": "slept badly",
  "exercises": [
    { "name": "Bench Press", "notes": "", "planned_pos": 2,
      "sets": [ { "weight_kg": 60, "reps": 8, "rpe": 8, "rest_s": 120, "done_at": "2026-09-24T07:58:12" } ] }
      // weight null = bodyweight; rpe and rest_s nullable. rest_s = measured rest AFTER that set (from the in-app rest timer)
      // done_at = local time the set was ticked done (when the rest started); planned_pos = 1-based place in the plan,
      // absent if the exercise was added on the day. Both exist on sessions after 17 Nov 2026. Exercises are saved in the order
      // they were done, so the real order and pairs (overlapping set times) can be read from the data.
  ]
}
```

## After each session ("analyse my last session")

When JP taps Finish, the server runs Claude Code headless with `prompts/analyse.md`, which writes `data/analyses/<id>.md` and a new `data/next.json`. If that isn't available, or JP asks in chat, follow `prompts/analyse.md` yourself for the latest session, then run `/usr/bin/python3 summarize.py > data/SUMMARY.md`.

## After a missed gym day

After midnight the server checks whether the day before was a gym day (`days` in `data/goal.json`) with no session. If so it runs Claude Code headless with `prompts/replan.md`, which rewrites `data/next.json` (next gym day) and `data/plans/<date>.json` for the rest of that week. "Can't train today" in the Today tab does the same at once. `replan_note` in `next.json` is shown to JP above the plan. If the CLI is signed out, the app says so and tries again every 3 hours; you can also follow `prompts/replan.md` yourself in chat, then set `handled` to the last missed day and move past plans to `data/plans/old/`.

## When asked to recommend changes

1. Read `data/SUMMARY.md`. Open individual session files only if you need more detail.
2. Check the recommendations against `profile.md`: goals, injuries, and how many days a week JP can train.
3. Look for: stalled lifts (e1RM flat for 3+ sessions), regressions, muscle groups with too little weekly volume or none, frequency gaps, rising RPE at the same load (fatigue), notes that mention pain, and rest periods that are too short or too long for the goal (session log shows avg rest per exercise).
4. Give concrete changes: exercise, sets x reps, load or RPE target, and the reason, citing the numbers you saw.
5. If JP agrees, update `data/next.json` (and `data/program.md` for rule changes) and then run `/usr/bin/python3 summarize.py > data/SUMMARY.md`.

## Editing data

- Keep the same names for the same exercise (e.g. always "Bench Press", not "bench"), because progression is grouped by exact name.
- Weights are in kg.
- After writing session files by hand, regenerate the summary: `/usr/bin/python3 summarize.py > data/SUMMARY.md`.

## Running

- Web UI: http://localhost:8090 (also on the LAN at http://<this Mac's IP>:8090)
- Runs as LaunchAgent `com.jp.training` (`~/Library/LaunchAgents/com.jp.training.plist`) and starts at login. Logs are in `logs/`.
- Restart: `launchctl kickstart -k gui/$(id -u)/com.jp.training`
- Notifications (`notify.py`, `webpush.py`) need the app opened over https; see README. After changing Python files, restart; `static/` is read on every request.
- Tests: `/usr/bin/python3 -m unittest discover tests`. Icons are drawn by `tools/make_icons.py`.
- Use `/usr/bin/python3` (arm64). `/usr/local/bin/python3` is x86 Homebrew and this Mac has no Rosetta. Stdlib only, Python 3.8, so no new syntax.
