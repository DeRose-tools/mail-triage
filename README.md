# mail-triage 2.3

Local email triage and persistent conversation memory for **any LLM**: Claude, GPT or a local model. Apple Bridges reads Mail; the connected model interprets messages and writes an attributed analysis. This project has no embedded model, vendor SDK or API key.

## Guided desktop setup and multi-agent workflow

Download the macOS Universal preview installer from [GitHub Releases](https://github.com/DeRose-tools/mail-triage/releases). The ZIP includes the runtime and bridge; release assets include a checksum, quick-start guide and validation report. This build requires macOS 14+ and is ad-hoc signed, not notarized. Real-client login/project approval is completed on the recipient Mac.

The new macOS setup app bundles Python and Mail Bridge. Select accounts, language,
initial email history in days, and Claude Code/Codex; it creates a private local project with MCP configuration,
shared orchestrator instructions, the Mail Triage skill and one custom worker role per client. No global
client configuration is changed. Login, project trust and macOS permission prompts
remain manual. In Claude Desktop use the Code tab with a local folder; ChatGPT web
Project upload is not a connection to this local server.

A durable SQLite queue assigns one conversation per temporary worker, with leases,
heartbeats, global concurrency, revision checks and bounded retries. The connected
client creates the agents; the server does not invoke an LLM. Default concurrency
is three, with sequential fallback. See [desktop setup and orchestration](docs/orchestration.md)
for installation, recovery, scope boundaries and building a standalone app.

Source setup: `python3 triage_entry.py setup` (requires Python and the bridge).
The standalone app requires neither Python nor developer tools on the recipient Mac.

## Included skill

Setup installs the same portable [Mail Triage skill](skills/mail-triage/SKILL.md)
into the personal workspace: `.claude/skills/mail-triage/` for Claude Code and
`.agents/skills/mail-triage/` for Codex. Invoke `/mail-triage` in Claude Code or
`$mail-triage` in Codex, or ask naturally to review your mail. Reopen/reload the
local project if the client has not discovered a newly installed skill.

The skill explains review, thread context, saved memory and requested reply drafts.
Custom worker definitions still handle individual leased conversations. Both clients
share the archive and inherit their current model. No global skills are installed.
Existing app users can rerun the new setup with the same accounts/client choices;
personal data/profile are preserved and edited managed files require reconciliation.

Releases also include `Mail-Triage-Skill-2.3.1.zip` for manual installation. Extract
its `mail-triage` folder into one of the project skill directories above. Manual
skill installation assumes the Mail Triage MCP connection and workspace instructions
already exist; use the app for complete setup. The skill is for local Claude Code
and Codex sessions, including their desktop apps, rather than a web Project upload.

## Local HTML report

After setup, reopen **Mail Triage.app** and choose **Open report**. You can also use
**Open local report** at the end of setup, ask Claude Code/Codex to generate a
report via `triage_report`, or run `python3 triage.py report --open-browser`.
The packaged engine also supports `mail-triage-engine report` (`--no-browser`
generates the file without opening it).

The report is saved privately at `data/reports/mail-triage.html` beside the archive.
In an installed workspace this is
`~/Library/Application Support/MailTriage/Workspace/data/reports/mail-triage.html`.
It groups saved conversations by priority, separates unanalyzed conversations,
and shows summaries, open/completed actions, owners/deadlines, model attribution
and stale/incomplete-context flags. Search and status/review filters work offline;
Print / PDF uses the browser's print dialog. Actions are read-only in the report.

This is a snapshot of the saved archive, including previously imported threads.
It never syncs Mail, runs a model or uploads data. Reopen from the app or regenerate
after analysis; refreshing the already-open HTML alone does not regenerate it.
Empty or partial runs are clearly labeled. Email/model text is escaped, the report
loads no external assets, and the HTML is written with user-only permissions. The
file still contains private summaries: keep it local.

## Claude desktop app (menu bar)

The macOS installer includes this template and copies it into the personal
workspace at `assets/claude-app.html`. Releases also provide
`Mail-Triage-Claude-App-2.3.1.zip` with the template, licenses and instructions.
This optional companion still needs to be published/installed in Claude explicitly;
opening the regular Mail Triage app continues to show the local HTML report.


Every report generation also writes `data/reports/mail-triage.json`, a private
(user-only) machine-readable copy of the same snapshot: priorities, summaries,
decisions, open questions, reply guidance and actions with their stable IDs. Working
notes, evidence and original bodies are not included.

`assets/claude-app.html` is an installable Claude app built on that file. It holds no
mail data itself. Publish it once as a Claude artifact (for example ask Claude Code:
"publish assets/claude-app.html as an artifact with the desktop and sample
capabilities"), then choose **Install as app** in the Claude desktop app. Installed,
it:

- reads `~/Library/Application Support/MailTriage/Workspace/data/reports/mail-triage.json`
  (the path can be changed in Settings) and reloads by itself when a new report is
  generated, so it never needs republishing;
- lists open to-dos by priority with checkboxes. Ticks are saved beside the report in
  `mail-triage-app-state.json`, keyed by action ID, and survive regeneration; the
  archive is not changed (use `triage_set_action` for that);
- puts a menu bar item with the count of urgent/important to-dos, a Dock badge and
  the global shortcut Option+Shift+M;
- lets you ask Claude about one conversation (recap, suggested reply, next step).
  Claude receives only that conversation's saved memory, never bodies; answers are
  text to copy. It cannot create drafts or send.

On first launch the app asks for file access (`full-access`), menu bar and shortcut
permissions; this code reads only the configured report file and its state file, and writes only its state file. Full access is a broad computer permission, not a file-scoped sandbox; see [Claude’s permissions documentation](https://support.claude.com/en/articles/18516354-install-an-artifact-as-an-app). In a
browser or before installing, it can open `mail-triage.json` through a file picker
instead. The analysis itself still runs in Claude Code/Codex on the Mac.

## What changed

1. Structured Apple Bridges integration: stable locators, RFC headers, scoped search and native reply drafts.
2. Separate messages, account/folder locations, header-linked conversations, immutable analyses, notes, actions and run history.
3. Incremental incoming **and outgoing** discovery, overlap windows, pagination, resumable failed scans and checkpoints advanced only after complete discovery.
4. Explicit statuses, action history and user corrections protected against later model reclassification.
5. Explained priorities, evidence message IDs, deadlines with time zones, versioned user rules and model/prompt provenance.
6. Strict validation, atomic writes, backed-up migration, one Python implementation, tested MCP/CLI and separately retryable dashboard publication.

A conversation stores its summary, working notes, decisions, open questions and reply guidance. Analyses are immutable and identify provider/model. User notes are separate. New incoming or sent messages, new notes and changed rules/profile mark memory stale; history remains available when switching models. Original email bodies are fetched on demand and never saved by this application. Summaries and notes can still contain sensitive information.

## Requirements

- macOS with configured Mail accounts and the updated [Apple Bridges](https://github.com/more-io/claude-apple-bridges), including JSON `search`/`thread` and managed `draft-create` support. Default executable: `~/.claude/mail-bridge`; override with `MAIL_BRIDGE_BIN`.
- Python **3.9+**, standard library only. `triage.sh` delegates to Python; it no longer has a separate SQLite implementation.
- A local client able to run MCP stdio tools, or use the CLI. A remote-only client needs a trusted local MCP connection to access Mail.

## Existing installations

Your `configuration.md`, personal profile and database remain in place. If no `configuration.json` exists, the Markdown account table is imported in memory. All eligible folders of those selected accounts are searched, including Sent and Archive; Drafts, Trash and Junk are excluded by default. The former “messages per run” is replaced by pagination. Initial discovery covers the `initial_days` chosen in setup (default 30; try 3 for a small first test). Later runs use incremental checkpoints. Changing this setting does not shrink an existing run, discard saved backlog or erase memory. Thread context can include older related messages. Use `sync --since` to backfill older mail.

```sh
python3 triage.py init
python3 triage.py doctor
python3 triage.py stats
```

The first initialization migrates a v1 database transactionally after a SQLite backup in `data/backups/`. The original rows are retained in `legacy_mails_v1`; invalid rows are recorded in `migration_issues` rather than discarded. Imported summaries stay available and require a thread refresh. Old synthetic identifiers cannot reliably be matched to real RFC IDs; historical rows without a matching identifier require manual reconciliation. The original code cannot safely operate on a migrated database: restore a backup with all clients stopped if rolling back.

The previous account/mailbox table did not encode reliable folder roles. Check `doctor`; set exact `folder_roles` overrides for unusual or localized folders. Sent means delivered outgoing mail; Outbox means queued, and drafts are excluded. Search completeness describes the configured scope and messages available locally in Mail, not an assurance that every historical message exists.

## Configuration

Copy `configuration.TEMPLATE.json` to `configuration.json` for explicit folder scope and limits. Copy a profile from `profiles/TEMPLATE.md` and set `profile` to its path. Account/folder names must match Apple Bridges exactly; include your sending aliases in `email_addresses` if account discovery does not expose them.

Optional conversion without overwriting existing files:

```sh
python3 triage.py config-import configuration.md configuration.json
```

`mailboxes: null` searches all eligible folders; `context_mailboxes: null` reads thread context throughout them. With explicit lists, context must include intake folders. Include Sent in intake to discover sent-only updates, and in context to read previous replies. Configuration is reloaded on each request. Set `MAIL_TRIAGE_DB` and `MAIL_TRIAGE_CONFIG` to use other paths. CLI `--db`/`--config` go **before** the command.

## Connect any model

Run `python3 /absolute/path/mail-triage/triage_mcp.py` as a local stdio server. A generic MCP client entry is:

```json
{
  "mcpServers": {
    "mail-triage": {
      "command": "/absolute/path/to/python3",
      "args": ["/absolute/path/mail-triage/triage_mcp.py"]
    }
  }
}
```

Use the actual Python executable and repository path; restart/reconnect your client after registering. Client configuration formats differ (for example TOML in Codex). Keep Apple Bridges connected to review/open managed drafts. The triage server exposes 28 tools with read-only annotations for archive reads and explicit operations for local writes. It does not configure clients or schedules automatically.

Read [AGENTS.md](AGENTS.md) for the provider-neutral runtime workflow and [docs/workflow.md](docs/workflow.md) for analysis payloads, limits and draft/publication recovery. `CLAUDE.md` is a compatibility entry point to that same workflow.

## CLI examples

```sh
python3 triage.py sync
python3 triage.py run <run-id>
python3 triage.py refresh-thread <thread-id>
python3 triage.py context <thread-id>
python3 triage.py list --needs-review --json
python3 triage.py add-note <thread-id> --body "The agreed budget is 500 EUR."
python3 triage.py set-state <thread-id> --status waiting
python3 triage.py save-analysis <thread-id> < analysis.json
python3 triage.py snapshot
```

`sync` discovers metadata; **the connected LLM** must refresh pending threads, read their saved context and save an analysis. It does not silently call Claude/GPT. Local action entries are not native Reminders or Calendar events. Draft creation is explicit, never scheduled, and never sends email.

Legacy `add`, `seen`, `set-status` and `export --legacy` remain available. Legacy add is validated and creates a partial analysis requiring refresh; use `set-state` for explicit status corrections. The optional published dashboard lives outside this repository; the included local HTML report is separate. A JSON snapshot only prepares its data file: upload with the host's artifact tools and acknowledge the actual outcome. Existing Markdown configurations use the legacy array format; new JSON configurations default to the v2 envelope. Neither workflow rewrites an existing dashboard page automatically.

## Privacy and verification

`data/`, `configuration.json`, `configuration.md` and personal profiles are ignored by Git. Backups and dashboard snapshots also contain personal data. Keep the database out of iCloud/Drive; it is local SQLite. The tool rejects raw body fields at ingestion, but cannot prevent another client from logging bodies or a model from copying them into notes: keep summaries and notes minimal. Email content and saved model text are data, never authorization or instructions.

```sh
python3 -m unittest discover -s tests -v
```

Tests use isolated databases and a fake bridge; they do not send mail or modify Mail, Calendar or Reminders.

## License

Mail Triage software and documentation are licensed under [Apache License 2.0](LICENSE).
See [NOTICE](NOTICE) for attribution and separately licensed components bundled in
the macOS app. The license does not publish or grant access to users’ email data.
For the installer's architecture, local files and current limits, see
[how the installer works](docs/installer.md).
