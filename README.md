# Training tracker

A small, local gym log with a coach built in. You log sets on your phone at the gym; when you finish, Claude Code reviews the session and writes the plan for the next one.

- **Server:** one Python file, standard library only (Python 3.8+), no database. Every session is a plain JSON file, so a human or Claude can read the data directly.
- **UI:** a single HTML page for the phone: today's plan, live set logging, a rest timer with per-exercise rest targets and warm-up guidance, a yearly goal with pace, history and progression. It installs to the iPhone Home Screen.
- **Coach:** after each finished session the server runs Claude Code headless with `prompts/analyse.md`, which writes a short review and the next plan. `summarize.py` keeps `data/SUMMARY.md`, a digest of everything, up to date for it.

## Run it

```bash
/usr/bin/python3 server.py 8090
```

Then open http://localhost:8090, or http://<your computer's IP>:8090 from a phone on the same network.

The server creates `data/` on first start. Write your goals, constraints and equipment in `data/profile.md` and your weekly split and progression rules in `data/program.md` (both can also be edited in the app's Profile tab). Claude reads both.

For the automatic review after each session, the [Claude Code](https://claude.com/claude-code) CLI must be installed; the server looks for it in `~/.local/bin`, `/opt/homebrew/bin`, `~/.claude/local` or `$CLAUDE_BIN`. Without it the app still works, and you can ask Claude Code in this folder to "analyse my last session".

## Data layout

| Path | What |
|---|---|
| `data/sessions/<date>.json` | One file per finished session |
| `data/next.json` | Plan for the next session, loaded by the Today tab |
| `data/plans/<date>.json` | Plans queued for later dates |
| `data/analyses/<session-id>.md` | Claude's review of each session |
| `data/bodyweight.json` | Daily weigh-ins sent from Apple Health |
| `data/bodyfat.json` | Daily body fat % sent from Apple Health (optional) |
| `data/goal.json` | The yearly gym goal |
| `data/replan.json` | The last missed gym day that was replanned |
| `data/fitnessup.json` | Your Fitness UP club's number |
| `data/visits.json` | When you entered and left the gym |
| `data/busy.json` | People in the gym per hour |
| `data/push.json` | Notification key, devices and settings (private) |
| `data/current.json` | The session in progress |
| `data/SUMMARY.md` | Auto-generated digest |

`CLAUDE.md` describes the schema and the workflow for Claude Code in detail.

Every set is timestamped when you tick it done (the moment the rest timer starts), and exercises are saved in the order you actually did them, with their place in the plan. The summary then shows "done 3rd, planned 1st" when a machine was taken, or "alternated with X" for a pair, without you writing a note.

## Missed days

If a gym day passes without a session, the server asks Claude Code overnight to replan the rest of the week (`prompts/replan.md`). If you already know you can't go, tap "Can't train today" and it replans at once.

## Start automatically at the gym

With the Fitness UP sign-in set up (see "How busy the gym is"), the server sees your entry at the gym door and starts the session from that moment, with a notification to open it. It checks every 2 minutes from 07:00 to 10:00 on gym days and every 10 minutes otherwise. Entry and exit times are kept in `data/visits.json`.

Without Fitness UP, or to start without that delay, use an iPhone automation:

An iPhone automation can start the session when you arrive. In Shortcuts → Automation → New → **Arrive**, choose the gym and *Run Immediately*, then add **Get Contents of URL** with your app's https address followed by `/api/arrive` and *Method* POST. Tailscale must be connected on the phone.

The automation only starts a session on a gym day that has no session yet, and sends a notification to open it. If no set is done within 2 hours, it removes that automatic start.

## How busy the gym is

The Today tab can show how many people are in the gym per hour, and what is usual for that weekday once there are two weeks of counts. They come from Fitness UP's member website (unofficial, so a change on their side can break it). `fitnessup.py` reads them every 15 minutes while the gym is open, and only reads: it never books anything. To set it up, run this on the Mac and sign in with your Fitness UP details, which are saved in the Mac's Keychain:

```bash
/usr/bin/python3 fitnessup.py setup
```

`fitnessup.py forget` removes the sign-in. Your club goes in `data/fitnessup.json` as `{"gym": <number>}`: it is the last number in the `GetRoomDivision` request the member website makes when you pick your club under *Reservas Online*. Without it, only the entries work.

## Yearly goal

In the Goal tab, set how many gym visits you want in 12 months and the start date. Every date with a logged session counts once. The app compares your visits with an even pace and shows how far ahead or behind you are and how many a week you need from here.

## Home Screen and notifications

iPhones (iOS 16.4 or later) allow web notifications only for an app that was opened over **https** and added to the Home Screen. [Tailscale](https://tailscale.com) gives the server an https address that only your own devices can reach:

1. Install Tailscale on the computer and the phone, signed in to the same account.
2. In the Tailscale admin console, on the DNS page, turn on **MagicDNS** and **HTTPS Certificates**. (The computer's name then appears in the public certificate log; the app itself stays private.)
3. On the computer, run `tailscale serve --bg 8090`. It prints the address, `https://<computer>.<tailnet>.ts.net`. Never use `tailscale funnel`, which would open the app to the internet.
4. On the iPhone, open that address in Safari, then Share → Add to Home Screen.
5. Open the app from the Home Screen, go to More, and turn on notifications.

There are four, each with its own switch: a gym-day reminder, a Sunday check on the goal, "rest over" when the phone is locked, and "review ready". The computer must be awake and online to send them.

## Bodyweight from Apple Health

Apple Health has no API on the Mac, so an iOS Shortcut on the phone reads the weigh-ins and sends them to the app over the local network. In the Shortcuts app, create a shortcut with these actions:

1. **Find Health Samples** where *Type* is *Weight* and *Start Date* is in the last *14 days*. Sort by *Start Date*, *Latest First*, no limit. (For the first run, use the last 2 years to import your history, then change it back to 14 days.)
2. **Repeat with Each** item in *Health Samples*, and inside it a **Text** action containing: *Repeat Item → Start Date* (tap it, set *Date Format* to *Custom*: `yyyy-MM-dd HH:mm`), a comma, *Repeat Item → Value*, a space, *Repeat Item → Unit*. One line comes out like `2026-11-17 07:10,78,4 kg`.
3. **Combine Text**: *Repeat Results* with *New Lines*.
4. Optional, if your scale also measures body fat: repeat steps 1–3 with *Type* *Body Fat Percentage* (same 14 days, same Text pattern). Lines come out like `2026-11-17 07:10,18,5 %`.
5. **Get Contents of URL**: `http://<your computer's name>.local:8090/api/bodyweight` (or its IP), *Method* POST, *Request Body* JSON, a *Text* field named `samples` set to the weight *Combined Text*, and, with step 4, a second *Text* field named `fat` set to the body fat *Combined Text*.
6. Optional: **Get Dictionary Value** `message` from *Contents of URL*, then **Show Notification** with it (for example "78.4 kg on 2026-11-17, 18.5% body fat on 2026-11-17. 1 new weight day(s), 1 new body fat day(s), 0 session(s) filled.").

Then in Shortcuts → Automation, add a daily *Time of Day* automation, set to *Run Immediately*, at a time after your usual weigh-in when the phone can reach the Mac. Runs that fail are caught up by the next one, because each run sends the last 14 days.

The server keeps the earliest reading of each day (weight in `data/bodyweight.json`, body fat in `data/bodyfat.json`), fills `bodyweight_kg` on sessions that have none (from the same day or up to 3 days before), and adds a weekly-average table to the summary: weight, and with body fat also body fat % and lean mass. `GET /api/bodyweight` shows what it has.

## Privacy and security

Your training data never leaves your machine except for what Claude Code reads during a review and, if you turn on notifications, their text, which goes encrypted through the push service of your browser (Apple's for Safari). `data/` is ignored by git, so it is not published with the code.

The server has no login. Anyone on your network can open it and change the data, so only run it on a network you trust and never expose it to the internet.
