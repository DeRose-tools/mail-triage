# How the macOS installer works

Mail Triage.app is a standard macOS app bundle distributed in a ZIP. It is not a
system .pkg installer and does not embed an LLM. A small native Swift/Cocoa
launcher starts the included engine. On first use it opens setup; when a workspace is configured it offers Open report, Setup or Cancel.

## Components

- `macos/Launcher.swift`: native app entry point; starts the setup engine and shows
  a macOS error dialog if startup fails. LSUIElement keeps it an accessory app.
- `triage_entry.py`: engine entry point with setup, MCP and CLI modes.
- Python code/runtime: bundled with PyInstaller so the recipient does not need
  Python, pip, Xcode or Git. Freezing packages the Python interpreter; it does not
  turn the whole Python application into native Swift.
- `assets/setup.html`: HTML/CSS/JavaScript wizard served locally. No CDN or online
  service is needed to display the setup interface.
- Native `mail-bridge`: compiled from Apple Bridges. It talks to Mail using Apple
  events, under macOS automation permissions. It needs Mail accounts already set up.
- SQLite archive: persistent per-user thread metadata, model memory and job queue.

## Setup sequence

1. The launcher starts `mail-triage-engine setup`.
2. The engine listens on 127.0.0.1 with a random port and random setup token, then
   opens that URL in the default browser. It is not a public web server.
3. Find my mail accounts reads account/folder metadata only, including configured
   email addresses. macOS can prompt for permission to control Mail.
4. The user selects accounts, client(s), language, timezone, initial email history in days and concurrency. The
   wizard can map an unusual Sent folder name explicitly.
5. Create my workspace copies the app to `~/Applications/Mail Triage.app` and writes
   a private project under `~/Library/Application Support/MailTriage/Workspace`.
6. The user signs in to Claude Code/Codex, chooses the LOCAL project and approves
   project trust/MCP once. Some client versions require manual folder selection.
7. Finish setup stops the local wizard server. Closing the browser alone is not
   the same action; the server also has a one-hour lifetime limit.

## Installed files

The app bundle contains executables, Python runtime, setup/report HTML and JavaScript resources and license
notices. The personal workspace contains AGENTS.md/CLAUDE.md, START-HERE.md,
configuration.json, a profile, .mcp.json for Claude Code, .codex/config.toml and
worker definitions for both clients. It also installs the portable Mail Triage skill
under `.claude/skills/mail-triage/` and/or `.agents/skills/mail-triage/` for the
selected clients, including Codex display metadata. Invoke `/mail-triage` in Claude
Code or `$mail-triage` in Codex; natural language can also trigger it. Database and snapshots live under data/.
The app does not edit the user's global client settings or copy developer accounts,
credentials, profiles or email databases. No administrator installation is needed
for these user-owned locations; macOS/organization policy can still require approval.

## Normal use

After setup, work in Claude Code or Codex. The client starts the same engine in MCP
mode using the generated project configuration. The model runs in that client;
Mail Triage handles local tools, thread memory, exclusive job claims and retries.
The setup browser page does not need to stay open. The installed app must remain
at its configured path because the project points to the engine inside its bundle.

The app has no separate cloud service or bundled model/API credentials. Text fetched
for analysis is passed to the chosen client; a remote LLM can process it remotely.
Local storage therefore does not imply that model processing happens offline.

## Build and verification

`scripts/build_macos.py` compiles the Swift launcher/Mail bridge for the requested
architecture, combines Intel/Apple Silicon slices for universal2, freezes selected
Python modules/resources and the canonical `skills/mail-triage/` folder with PyInstaller, generates Info.plist and includes license
notices. It signs/verifies the bundle and produces a ZIP plus SHA-256 checksum.
The current build targets macOS 14+ and includes both architectures; native execution
has been tested on Apple Silicon, not on an Intel Mac or every supported OS version.

This preview is ad-hoc signed, not Developer-ID notarized. macOS may require Privacy
& Security → Open Anyway after review. Do not disable Gatekeeper. The checksum
checks file integrity; it is not notarization or a security audit. No automatic
updater, background LaunchAgent, schedule or automatic sending is installed.

Setup updates preserve personal profile/data, back up generated settings and refuse
to overwrite manually edited managed instructions. Removing the app does not remove
the private workspace/archive; back up or remove those separately as appropriate.

Apache-2.0 covers Mail Triage code/documentation. Bundled Apple Bridges, Python and
PyInstaller retain their own licenses/notices. See LICENSE and NOTICE.

## Initial history window

Setup exposes **Initial email history (days)**, saved as `initial_days` (whole
number 1–36500, default 30). For a smaller first test choose 3 days and one account.
This controls first discovery for scopes without a checkpoint; subsequent reviews
remain incremental. Thread refresh may retrieve older linked messages for context.
Changing the setting does not remove existing archive/backlog or narrow an ongoing
run. Stop ongoing client work before reconfiguring; a changed configuration requires
a new run rather than resuming the old one. No checkpoint reset or email deletion
is performed by setup.

## Open the local report

Reopening an installed/configured app offers **Open report**, **Setup**, or Cancel.
Open report runs the engine in `report` mode, renders a fresh archive snapshot to
`Workspace/data/reports/mail-triage.html`, and opens that file in the default browser.
It does not run account discovery, sync Mail, invoke a model or upload a snapshot.
The setup completion page also has **Open local report**. With no saved archive the
report shows an empty state; ongoing/partial discovery and stale summaries remain
visible. Reopen/regenerate after analysis; browser reload is not a data refresh.

For an app update, close ongoing client work, open the newly downloaded app and
choose **Setup** once to copy it to `~/Applications` and update project files.
Afterward reopen that installed app and choose **Open report**. CLI/MCP report
commands are also available, with browser opening opt-in for those tools.

## Claude companion in the rebuilt app

The optional data-free `assets/claude-app.html` template is bundled with the engine
and copied to the personal workspace during setup. It is also distributed as
`Mail-Triage-Claude-App-2.3.1.zip` with license notices and installation instructions.
The report command creates the private `mail-triage.json` required by that companion.
Setup does not publish an artifact, install a Claude app or grant permissions;
those steps are explicit and separate. The companion API is regression-tested with
stubs; its real installed Claude runtime has not yet been tested.
