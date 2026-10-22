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
- `data/current.json`: the session in progress, if JP is at the gym right now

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
    { "name": "Bench Press", "notes": "",
      "sets": [ { "weight_kg": 60, "reps": 8, "rpe": 8, "rest_s": 120 } ] }
      // weight null = bodyweight; rpe and rest_s nullable. rest_s = measured rest AFTER that set (from the in-app rest timer)
  ]
}
```

## After each session ("analyse my last session")

When JP taps Finish, the server runs Claude Code headless with `prompts/analyse.md`, which writes `data/analyses/<id>.md` and a new `data/next.json`. If that isn't available, or JP asks in chat, follow `prompts/analyse.md` yourself for the latest session, then run `/usr/bin/python3 summarize.py > data/SUMMARY.md`.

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
- Use `/usr/bin/python3` (arm64). `/usr/local/bin/python3` is x86 Homebrew and this Mac has no Rosetta. Stdlib only, Python 3.8, so no new syntax.
