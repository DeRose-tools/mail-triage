# Configuration — <name>

Filled in during setup (see "First-time setup" in CLAUDE.md). Personal: this file is not committed to git.

## Language
- Preferred language: <language>
- Used for: summaries, suggested actions, dashboard text, notes to the user.
- Emails in another language: translate the key points into the preferred language and start the summary with "[from <Language>]". Translate the whole email on request.
- Reply drafts: in the sender's language, with a translation in the preferred language shown below the draft.

## Mailboxes
Use the names exactly as `mail_read mailboxes <account>` lists them (they can be localized).

| Account | Mailbox | Read | Messages per run |
|---|---|---|---|
| <account> | <mailbox> | yes | 30 |

## Schedule
- Runs: <days> at about <time> (<time zone>)
- Needs: the Mac awake and Claude desktop open
- Already stored emails are skipped

## Dashboard
- Artifact: <link>
- Each run uploads a new version of its data file; the page itself is not rewritten.

## Safety
- Mail is read only: no sending, deleting or moving. Drafts open in Mail and the user sends them.
- The mailbox owner agreed, and institutional data-protection rules allow it: <yes/no, who confirmed>
