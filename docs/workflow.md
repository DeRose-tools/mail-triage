# API and recovery guide

The CLI and MCP tools share `mail_triage.api.Application`. MCP tools are prefixed `triage_`; CLI operation names use hyphens. `python3 triage.py <command> --request '<JSON object>'` accepts the same operation arguments. The stdio server writes one JSON-RPC response per line; diagnostics never belong on stdout.

## Full thread context

`sync` discovers metadata in all configured intake folders, including Sent. Its first run uses the initial_days chosen in setup (default 30). `sync --since 2020-01-01` explicitly backfills older mail. Later runs use checkpoint minus overlap; failed scopes restart at offset zero, with idempotent ingestion. A changed scope requires a new run. Mail's live offsets can change while syncing; overlap reduces this risk, while scan errors/limits prevent checkpoint advance. It is not a transactional Mail snapshot.

`refresh-thread` follows Message-ID/References/In-Reply-To links across configured context folders and accounts. It can recover older parents outside the intake date window. Same subject alone never groups messages. RFC copies share an internal message UUID and retain separate account/folder locators; conflicting RFC metadata is retained and flagged for review.

Native bodies exist only in the refresh response. Each body is capped by body_limit (default 12,000 characters, max 60,000); total transient body text is capped at 150,000 characters. Page/scan/traversal limits, missing headers/parents, unavailable messages and truncated bodies make coverage incomplete. Raise appropriate config limits and refresh, or use Apple Bridges read for specific original messages; the saved analysis must remain marked partial while archive coverage is incomplete. For very long threads, read selected originals and retain a factual incremental memory rather than claiming the entire history was read.

Context metadata is paginated with message_offset/limit; standalone notes with note_offset/note_limit; actions with action_offset/action_limit. Follow next_*_offset until null. `refresh-thread` includes only the first metadata/notes/actions page, even though its bodies may span more messages. All basis IDs are provided for reference, not as evidence that the model has actually read every item. Missing references are reported rather than silently filled in.

Folder roles are conventional-name hints and explicit overrides, not native IMAP role guarantees. `doctor` exposes roles and scope. No thread API can recover messages absent from Mail's local accessible folders. Outbox is queued; Sent is delivered. A copied outgoing message in an unknown-role folder is not automatically proof of delivery.

## Save model memory

After refresh/context, construct this payload with real current values. `basis_message_ids` and `basis_note_ids` identify what the model considered, using the archive's internal UUIDs (not RFC IDs or native source locators).

```json
{
  "thread_id": "<thread UUID>",
  "analysis": {
    "expected_revision": 4,
    "client_key": "<new operation UUID>",
    "provider": "<actual provider>",
    "model": "<actual model or honest unknown identifier>",
    "prompt_version": "triage-v2",
    "rules_version": "<copy context.rules_version>",
    "basis_message_ids": ["<message UUID>"],
    "basis_note_ids": [],
    "summary": "The supplier confirmed the price. We still need to choose a delivery date.",
    "notes": "Keep the agreed budget in mind; do not make a new spending commitment.",
    "decisions": ["Price accepted by the user in the sent reply."],
    "open_questions": ["Which delivery date works?"],
    "reply_guidance": "Ask for available dates; avoid repeating the price negotiation.",
    "priority": "important",
    "category": "Projects",
    "priority_reason": "The supplier is waiting for our date selection.",
    "evidence": ["<message UUID>"],
    "context_complete": true,
    "needs_review": false,
    "intent": "request",
    "status": "todo",
    "actions": [{
      "client_key": "choose-delivery-date",
      "title": "Choose delivery date",
      "owner": "user",
      "due": "2027-01-10",
      "time_zone": "Europe/Berlin",
      "evidence": ["<message UUID>"]
    }]
  }
}
```

The server forces incomplete/review status if basis coverage is partial, even when the model claims complete. Optimistic revision checking prevents old-context overwrites. Replaying the same client_key and identical payload returns the original analysis; changing the payload under that key is rejected. Each successful new analysis is appended. Manual notes increment the context revision. Rules and profile versions invalidate previous classification independently of message changes.

Analysis notes are stored in the immutable analysis record; triage_add_note adds separately attributed persistent notes. Use origin=model plus provider/model for an LLM-created standalone note. User notes/overrides require an explicit user statement. Manual priority/category/status fields and manually edited action entries survive subsequent model suggestions. Actions omitted from a later analysis are retained until explicitly updated; use their stable client_key to update them rather than creating duplicate tasks.

Action status values: todo/waiting/done. Dates can be YYYY-MM-DD or an ISO timestamp; date-only deadlines stay date-only. Timestamp offsets are normalized, with the original IANA time zone retained. Ambiguous/nonexistent naive daylight-saving times are rejected; specify an offset. Model actions require message evidence. These are local action records, with no Calendar or Reminders side effects.

Rules support conditions sender (exact address), subject_contains and account_id, combined with AND; rules may set minimum priority and category, plus position and enabled. Provide description and conditions to save-rule. Rule matching is deterministic; saved analyses retain evidence and a priority reason. User corrections are stronger than model/rule suggestions.

## Drafts

Call reply-draft with thread_id, body, expected_revision and unique client_key; reply_all and from are optional via JSON/MCP. It refreshes context before a new creation and rejects a changed revision, so reread and revise before retrying. It selects a current authorized original locator and invokes native draft-create --id. It never uses --force or a send operation. A repeated successful key returns its prior draft; an uncertain outcome blocks automatic retry. Inspect Mail before creating another draft under a new key. Use Apple Bridges draft-read/draft-open/draft-update to review the resulting managed draft; sending remains a user action in Mail.

## Dashboard publication

snapshot creates a private immutable JSON file under data/outbox and records publication_id/content_hash. It does not upload, replace the page or claim success. Upload this exact file using the host's artifact tool. Then call publication with the same ID/hash, state=published and the actual artifact reference; failed requires an error string. After upload failure, snapshot with the same publication_id returns the same saved bytes/hash even if classifications changed meanwhile. Reclassification is unnecessary for upload retry. A crash before a snapshot is journaled can leave an orphan file; use a new publication_id rather than overwriting it.

Failed/partial discovery requires explicit allow_partial=true for a new snapshot. Stale or incomplete analyses remain visible through coverage/needs_review flags. v2 export is an object containing schema_version, generated_at, time_zone, last_run, threads and coverage. Legacy CLI export --legacy returns an array; the MCP equivalent wraps the array in {"ok":true,"rows":[...]}. Existing imported Markdown settings use legacy snapshots, while JSON defaults to v2. Both preserve summary/action/date/time fields and add stable conversation/account/source metadata. Model working notes and raw bodies are excluded from dashboard exports.

## Migration and rollback

Initialization backs up SQLite before changing v1 tables. The migration and original-table rename happen in one transaction. Invalid rows are retained with migration_issues; inspect the migration report and resolve them explicitly. Old rows may lack reliable RFC headers; their memory is kept with legacy provenance and flagged stale. A real message with a matching legacy RFC identifier adopts its original summary/thread. Synthetic old keys may leave separate historical records until reconciled.

Stop all clients before rollback, keep a copy of the v2 database for recovery, then restore the migration backup and use the matching old code. Migration backup creation is automatic; it is not an ongoing backup policy. Retain private backups according to the user's needs. Never commit databases, snapshots, configuration or personal profiles.

## Local HTML report

`triage_report` generates a private HTML snapshot at `data/reports/mail-triage.html`.
Its optional `open_browser` boolean defaults to false. `python3 triage.py report
--open-browser` generates and opens it; `triage_entry.py report --no-browser` uses
the installed workspace without opening it. The app offers Open report after setup.

This is separate from immutable JSON publication snapshots and acknowledgements:
it does not create a publication or change discovery/analysis state. Each generation
atomically replaces the local report with current saved archive data. All thread
pages are included, with urgent/important/normal/low and not-yet-analyzed groups,
summary/action information, stale/review/coverage flags and discovery status. Search,
status and review-only filters run entirely in the browser. Actions are read-only.
No original bodies or working notes are exported. No external resources are fetched;
untrusted text is escaped and only the bundled hash-authorized script can execute.

The same generation writes `data/reports/mail-triage.json` (schema
`mail-triage-app/1`, mode 0600) from the same atomic snapshot, and the result carries
its path as `app_data_path`. It adds each analysis's decisions, open questions and
reply guidance, keeps working notes/evidence/bodies out, and gives actions their
stable IDs. `assets/claude-app.html` (an installable Claude artifact using the
`desktop` and `sample` capabilities) reads it and keeps checklist ticks in
`mail-triage-app-state.json` beside it. Ticks are a local overlay: they never write
the archive, so an action the user wants closed for every client still goes through
`triage_set_action`.
