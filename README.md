# Training tracker

A small, local gym log with a coach built in. You log sets on your phone at the gym; when you finish, Claude Code reviews the session and writes the plan for the next one.

- **Server:** one Python file, standard library only (Python 3.8+), no database. Every session is a plain JSON file, so a human or Claude can read the data directly.
- **UI:** a single HTML page for the phone: today's plan, live set logging, a rest timer with per-exercise rest targets and warm-up guidance, history and progression.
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
| `data/current.json` | The session in progress |
| `data/SUMMARY.md` | Auto-generated digest |

`CLAUDE.md` describes the schema and the workflow for Claude Code in detail.

## Privacy and security

Your training data never leaves your machine except for what Claude Code reads during a review. `data/` is ignored by git, so it is not published with the code.

The server has no login. Anyone on your network can open it and change the data, so only run it on a network you trust and never expose it to the internet.
