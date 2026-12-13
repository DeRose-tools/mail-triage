# Provider-neutral orchestration and desktop setup

The server coordinates durable work; Claude Code/Codex create the actual subagents.
No vendor API key/model SDK is embedded and no LLM is invoked by Python itself.
The parent delegates one conversation per worker and receives compact outcomes.
Memory remains in SQLite across workers, client restarts and provider switches.
If a client cannot spawn agents, the same protocol can be executed sequentially.

## Run protocol

1. `triage_sync` once; retain the run ID and discovery errors.
2. `triage_work_prepare(run_id, batch_id)` creates/resumes a batch. It also includes
   authorized stale backlog (notes/rules/profile changes). Reuse batch_id after a
   parent restart; creating a new batch does not bypass global thread leases.
3. `triage_work_claim(batch_id, worker_id, claim_key)` atomically reserves a job.
   Pass its job ID/token and analysis_key to exactly one `mail_thread_worker`.
   Identical claim keys recover the same assignment. Use a new key after expiry.
4. Worker calls `triage_work_context(refresh=true)` to refresh incoming/sent context.
   Follow metadata/note/action pages with refresh=false. Heartbeat before expiry.
   `MAIL_BUSY` means another process is reading Mail: retain the assignment and
   retry shortly. Mail reads are serialized with a crash-released filesystem lock.
5. Worker calls `triage_work_complete` with the standard analysis schema, current
   revision/rule version and analysis_key as client_key. Analysis save and job
   completion share a SQLite transaction. Conflicts require refresh/recompute.
6. Parent checks paginated `triage_work_status`, refills slots and summarizes
   urgent/review/failed work. It does not collect every email body in its context.

Default: 3 workers globally per shared configuration/database, 15-minute renewable
leases, at most 3 automatic attempts. Configure max_workers (1–8) explicitly. Expired
leases are requeued or fail after the attempt limit; an old worker cannot save.
Two components discovered to be one conversation can invalidate one assignment.
`LEASE_LOST` is terminal for that worker. Never bypass it through save-analysis.
`finished` can still have review/failed/superseded jobs: inspect needs_attention.
An explicit `work-retry` creates a fresh job, without reusing analysis client keys.
Review jobs are not retried indefinitely. Duplicate queued work can be skipped when
another client has already saved current, complete memory.

The queue is an additive v2 database extension, versioned separately. Its first
use backs up an existing nonempty archive before creating work tables. Original
messages/analyses/notes are retained. The mailbox lock is keyed by database path;
all participating clients must use the same archive/configuration.

## Instructions versus enforcement

The portable `skills/mail-triage/SKILL.md` is installed in project-local
`.claude/skills/mail-triage/` and `.agents/skills/mail-triage/` discovery locations
for selected clients. It routes review and requested replies through the existing
MCP protocol; it neither starts a model nor replaces worker roles.

The generated AGENTS.md is the shared orchestrator policy; CLAUDE.md points to it.
The generated .claude/agents/mail_thread_worker.md restricts the Claude worker to
four queue tools. .codex/agents/mail_thread_worker.toml defines the same role and
inherits the root model/provider/MCP configuration. Project .mcp.json and
.codex/config.toml connect the same private server/archive in both clients.

A dedicated `triage_mcp.py --worker` or `triage_entry.py mcp --worker` connection
exposes only the four worker tools and enforces that restriction in Application.
Native Codex agents inherit their parent's MCP connections; their instructions
are workflow scoping, not an OS security boundary. Do not claim that a prompt
alone isolates tools or data. The lease APIs enforce ownership for queued writes.
No runtime has authority to send, publish, schedule or create drafts during triage.
Explicit user-requested draft review remains available through the parent tools.

## Supervisor installation

Use the self-contained Mail Triage.app from the release ZIP. The recipient needs
macOS 14+, Apple Mail with accounts already configured, and the chosen AI client.
Python, Xcode, Git and manual JSON/TOML editing are unnecessary for this app build.

1. Extract and open the app. A local non-notarized build may require macOS
   Privacy & Security → Open Anyway after review. Do not disable Gatekeeper.
2. Choose Find my mail accounts and approve macOS Mail automation if prompted.
   Only account/folder metadata is read during setup; no messages are analyzed.
3. Select accounts, Claude Code/Codex, summary language, timezone, initial email history in days and concurrency.
   Check unusual Sent folder names; the wizard can set an exact role override.
4. Create the workspace. The packaged app installs under ~/Applications and the
   project/data live under ~/Library/Application Support/MailTriage/Workspace.
5. Open that folder as a LOCAL project in the client. Sign in, review/trust the
   project and approve its MCP connection. In Claude Desktop, use Code → Local;
   the ordinary Claude chat tab is not the same project runtime. The launcher uses
   --desktop only when the installed CLI advertises it, otherwise folder selection
   in the app is manual. Codex uses `codex app <workspace>` when available.
6. Invoke `/mail-triage` in Claude Code or `$mail-triage` in Codex, or paste the supplied start request. Agents run only when the user requests triage.

Setup uses a loopback-only random port and one-time session token, requires the
same Origin/Host for POSTs and serves no third-party assets. Finish closes its
server (also bounded to one hour). It never changes global client settings or
copies the developer's credentials, configuration, profiles or database. Updates
back up generated files and refuse to overwrite manually modified project rules;
personal profiles/data are preserved. Keep private workspace/backups off Git.

Uploading these files to a web Project is not installation. ChatGPT web connectivity
requires a remote/private-tunnel adapter and is not included in this local-client
release. There is no unattended daemon or scheduled task in this installer.

## Source setup and building

For developers with Python 3.9+ and Apple Bridges installed:

```sh
python3 triage_entry.py setup
python3 triage_entry.py setup --no-browser
python3 triage.py work-status --request '{"batch_id":"..."}'
python3 -m unittest discover -s tests -v
```

Build on macOS with PyInstaller 6.x in a dedicated environment:

```sh
python3 -m venv .build-env
.build-env/bin/python -m pip install 'pyinstaller>=6,<7'
.build-env/bin/python scripts/build_macos.py --bridge-source /path/to/claude-apple-bridges --output /path/to/empty/output --arch universal2
```

Universal builds require a universal Python runtime and standard extensions. Other
choices are arm64/x86_64. The build compiles native Mail/launcher binaries, freezes
Python plus selected code/assets, signs locally and writes a ZIP/checksum. The
PyInstaller cache is temporary and isolated. The default signature is ad-hoc;
a public trusted release requires Developer ID signing AND notarization. The
builder accepts --sign for an available identity but does not notarize or publish.

References for the client adapters:
- https://learn.chatgpt.com/docs/agent-configuration/subagents
- https://learn.chatgpt.com/docs/extend/mcp?surface=cli
- https://code.claude.com/docs/en/sub-agents
- https://code.claude.com/docs/en/desktop

Skill discovery references:
- https://learn.chatgpt.com/docs/build-skills
- https://code.claude.com/docs/en/skills

## Initial history window

Setup exposes **Initial email history (days)**, saved as `initial_days` (whole
number 1–36500, default 30). For a smaller first test choose 3 days and one account.
This controls first discovery for scopes without a checkpoint; subsequent reviews
remain incremental. Thread refresh may retrieve older linked messages for context.
Changing the setting does not remove existing archive/backlog or narrow an ongoing
run. Stop ongoing client work before reconfiguring; a changed configuration requires
a new run rather than resuming the old one. No checkpoint reset or email deletion
is performed by setup.
