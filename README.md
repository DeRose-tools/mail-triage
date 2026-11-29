# mail-triage

Email triage with Claude: it reads new messages from Mail.app, classifies and summarizes them, stores them in a local archive and refreshes a dashboard. Replies are prepared as drafts; the user always sends them.

## Requirements
- [claude-apple-bridges](https://github.com/more-io/claude-apple-bridges) installed (`mail-bridge`, `apple-bridges-mcp`), with the mail account configured in Mail.app.
- `python3` (included with the macOS Command Line Tools), or `bash` + `sqlite3` (both ship with macOS). Nothing to install.

## Contents
- `CLAUDE.md`: how Claude should run the workflow, including the first-time setup (language, mailboxes, schedule).
- `configuration.md`: the user's settings, created at setup (template: `configuration.TEMPLATE.md`).
- `triage.py`: local archive (`data/mail.db`), standard library only. Commands: `init`, `add`, `seen`, `list`, `export`, `set-status`, `stats`. `triage.sh` is the same thing as a shell script for the Terminal.
- `profiles/TEMPLATE.md`: profile template. Each user gets a `profiles/<name>.md` with the classification rules Claude learns over time.

## Privacy
`data/`, `profiles/` and `configuration.md` are excluded from git. Keep this folder out of iCloud and Drive: a synced SQLite database can get corrupted (or set `MAIL_TRIAGE_DB` to a path elsewhere). The archive holds only sender, subject, summary, priority and suggested action, never the email body.

## Setup
After installing claude-apple-bridges and this repo, open a Claude chat with Mail and the project folder connected and say: "set up mail-triage". Claude asks for your language, the mailboxes to read and the schedule, then creates `configuration.md`, runs a first triage and schedules the daily run.
