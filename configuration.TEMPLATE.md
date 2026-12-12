# Configuration — <name>

Personal settings, excluded from Git. New installations should prefer `configuration.TEMPLATE.json` for explicit folder scope and limits. This Markdown form remains supported for migration.

## Language
- Preferred language: Italian
- Time zone: Europe/Berlin
- Summaries, notes and actions use this language; drafts use the correspondent's language unless requested otherwise.

## Mail accounts

Copy exact account names from Apple Bridges. During legacy import, each selected account is searched throughout eligible folders, **including Sent and Archive**. Drafts, Junk and Trash are excluded by conventional folder names; use JSON `folder_roles` for unusual folder names. “Messages per run” is retained for old-file compatibility and no longer truncates discovery.

| Account | Mailbox | Read | Messages per run |
|---|---|---|---|
| <account> | <inbox folder> | yes | paginated |

## Schedule
- Optional requested schedule:
- Host/client that runs the LLM workflow:
- The Mac must be awake and the configured client/bridge available.
- This file does not create a scheduled task.

## Dashboard
- Artifact/reference:
- Legacy array format is used for imported Markdown settings.
- Prepare a snapshot, upload with the host tools, then acknowledge its actual outcome. The dashboard page is not rewritten automatically.

## Replies
- Create native reply drafts only when requested. The user reviews and sends through Mail.
