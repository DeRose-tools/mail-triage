CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS threads(
 id TEXT PRIMARY KEY NOT NULL, title TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 last_activity TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
 status TEXT NOT NULL DEFAULT 'todo' CHECK(status IN ('todo','waiting','done')),
 status_source TEXT NOT NULL DEFAULT 'system' CHECK(status_source IN ('user','rule','model','system')),
 priority TEXT NOT NULL DEFAULT 'normal' CHECK(priority IN ('urgent','important','normal','low')),
 priority_source TEXT NOT NULL DEFAULT 'system' CHECK(priority_source IN ('user','rule','model','system')),
 category TEXT NOT NULL DEFAULT 'Unclassified', category_source TEXT NOT NULL DEFAULT 'system',
 needs_review INTEGER NOT NULL DEFAULT 1, suggested_status TEXT,
 coverage_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS thread_aliases(alias TEXT PRIMARY KEY NOT NULL, thread_id TEXT NOT NULL REFERENCES threads(id));
CREATE TABLE IF NOT EXISTS header_links(key TEXT PRIMARY KEY NOT NULL, thread_id TEXT NOT NULL REFERENCES threads(id));
CREATE TABLE IF NOT EXISTS messages(
 id TEXT PRIMARY KEY NOT NULL, thread_id TEXT NOT NULL REFERENCES threads(id), rfc_id TEXT,
 sender TEXT NOT NULL, sender_address TEXT NOT NULL, subject TEXT NOT NULL,
 received TEXT NOT NULL, sent TEXT NOT NULL, recipients_json TEXT NOT NULL, cc_json TEXT NOT NULL,
 references_json TEXT NOT NULL, in_reply_to_json TEXT NOT NULL, direction TEXT NOT NULL,
 metadata_hash TEXT NOT NULL, first_seen TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_rfc ON messages(rfc_id);
CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(thread_id,sent);
CREATE TABLE IF NOT EXISTS locations(
 id INTEGER PRIMARY KEY, message_id TEXT NOT NULL REFERENCES messages(id), account_id TEXT NOT NULL,
 account TEXT NOT NULL, source_id TEXT NOT NULL, mailbox TEXT NOT NULL, direction TEXT NOT NULL,
 delivery_state TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
 first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
 UNIQUE(account_id,source_id,mailbox)
);
CREATE INDEX IF NOT EXISTS idx_locations_source ON locations(source_id);
CREATE TABLE IF NOT EXISTS message_aliases(alias TEXT NOT NULL, account_id TEXT NOT NULL,
 message_id TEXT NOT NULL REFERENCES messages(id), PRIMARY KEY(alias,account_id));
CREATE TABLE IF NOT EXISTS analyses(
 id TEXT PRIMARY KEY NOT NULL, thread_id TEXT NOT NULL REFERENCES threads(id),
 revision INTEGER NOT NULL, basis_hash TEXT NOT NULL, basis_json TEXT NOT NULL,
 provider TEXT NOT NULL, model TEXT NOT NULL, prompt_version TEXT NOT NULL, rules_version TEXT NOT NULL,
 summary TEXT NOT NULL, notes TEXT NOT NULL, decisions_json TEXT NOT NULL, questions_json TEXT NOT NULL,
 reply_guidance TEXT NOT NULL, priority_reason TEXT NOT NULL, evidence_json TEXT NOT NULL,
 context_complete INTEGER NOT NULL, needs_review INTEGER NOT NULL,
 proposed_status TEXT, intent TEXT NOT NULL, created_at TEXT NOT NULL, client_key TEXT NOT NULL,
 payload_hash TEXT NOT NULL, UNIQUE(thread_id,client_key)
);
CREATE TABLE IF NOT EXISTS notes(
 id TEXT PRIMARY KEY NOT NULL, thread_id TEXT NOT NULL REFERENCES threads(id), body TEXT NOT NULL,
 origin TEXT NOT NULL CHECK(origin IN ('user','model')), provider TEXT, model TEXT,
 evidence_json TEXT NOT NULL, created_at TEXT NOT NULL, client_key TEXT NOT NULL,
 UNIQUE(thread_id,client_key)
);
CREATE TABLE IF NOT EXISTS actions(
 id TEXT PRIMARY KEY NOT NULL, thread_id TEXT NOT NULL REFERENCES threads(id), client_key TEXT NOT NULL,
 title TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('todo','waiting','done')),
 origin TEXT NOT NULL CHECK(origin IN ('user','model')), user_edited INTEGER NOT NULL DEFAULT 0,
 owner TEXT NOT NULL, due TEXT, due_kind TEXT CHECK(due_kind IN ('date','instant')),
 time_zone TEXT, evidence_json TEXT NOT NULL, analysis_id TEXT REFERENCES analyses(id),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(thread_id,client_key)
);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, thread_id TEXT REFERENCES threads(id),
 kind TEXT NOT NULL, origin TEXT NOT NULL, data_json TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rules(id TEXT PRIMARY KEY NOT NULL, description TEXT NOT NULL,
 conditions_json TEXT NOT NULL, priority TEXT, category TEXT, enabled INTEGER NOT NULL DEFAULT 1,
 position INTEGER NOT NULL DEFAULT 100, version INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY NOT NULL, status TEXT NOT NULL,
 config_hash TEXT NOT NULL, started_at TEXT NOT NULL, completed_at TEXT, errors_json TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS checkpoints(scope_key TEXT PRIMARY KEY NOT NULL, account_id TEXT NOT NULL,
 mailbox_json TEXT NOT NULL, watermark TEXT NOT NULL, run_id TEXT NOT NULL REFERENCES runs(id));
CREATE TABLE IF NOT EXISTS run_scopes(run_id TEXT NOT NULL REFERENCES runs(id), scope_key TEXT NOT NULL,
 account_id TEXT NOT NULL, account TEXT NOT NULL, mailboxes_json TEXT NOT NULL, since_at TEXT NOT NULL,
 until_at TEXT NOT NULL, status TEXT NOT NULL, error_json TEXT, pages INTEGER NOT NULL DEFAULT 0,
 found INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(run_id,scope_key));
CREATE TABLE IF NOT EXISTS run_threads(run_id TEXT NOT NULL REFERENCES runs(id), thread_id TEXT NOT NULL REFERENCES threads(id),
 enrichment TEXT NOT NULL DEFAULT 'pending', classification TEXT NOT NULL DEFAULT 'pending', error_json TEXT,
 PRIMARY KEY(run_id,thread_id));
CREATE TABLE IF NOT EXISTS publications(id TEXT PRIMARY KEY NOT NULL, run_id TEXT REFERENCES runs(id),
 state TEXT NOT NULL, content_hash TEXT NOT NULL, created_at TEXT NOT NULL, published_at TEXT,
 artifact_reference TEXT, error TEXT, format TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS migration_issues(legacy_rowid INTEGER, reason TEXT NOT NULL, created_at TEXT NOT NULL);
INSERT OR IGNORE INTO meta(key,value) VALUES('schema_version','2');
INSERT OR IGNORE INTO meta(key,value) VALUES('rules_revision','1');
