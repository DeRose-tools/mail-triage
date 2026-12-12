"""Transactional archive, header-linked conversations and versioned LLM memory."""
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from .common import (ORIGINS, PRIORITIES, STATUSES, TriageError, boolean, choice, dumps,
                     email, fingerprint, integer, json_load, keys, mid, now, require,
                     string_list, text, utc, zone)


class Archive:
    def __init__(self, path, time_zone="UTC"):
        self.path = Path(path).expanduser().resolve()
        self.time_zone = time_zone
        zone(time_zone)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.conn = sqlite3.connect(str(self.path), timeout=10, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        os.chmod(self.path, 0o600)
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=10000")
        self.conn.execute("PRAGMA journal_mode=TRUNCATE")
        self._depth = 0
        self.migration = self._initialize()

    def close(self):
        self.conn.close()

    @contextmanager
    def atomic(self):
        name = "nested_%d" % self._depth
        if self._depth:
            self.conn.execute("SAVEPOINT " + name)
        else:
            self.conn.execute("BEGIN IMMEDIATE")
        self._depth += 1
        try:
            yield
            self._depth -= 1
            self.conn.execute("RELEASE SAVEPOINT " + name if self._depth else "COMMIT")
        except BaseException:
            self._depth -= 1
            if self._depth:
                self.conn.execute("ROLLBACK TO SAVEPOINT " + name)
                self.conn.execute("RELEASE SAVEPOINT " + name)
            else:
                self.conn.execute("ROLLBACK")
            raise

    def _initialize(self):
        tables = {r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "meta" in tables:
            row = self.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            require(row and row[0] == "2", "Unsupported archive schema; do not modify this database.", "SCHEMA_VERSION")
            return {"schema_version": 2, "migrated": False}
        legacy = "mails" in tables
        backup = None
        if legacy:
            directory = self.path.parent / "backups"
            directory.mkdir(mode=0o700, exist_ok=True)
            backup = directory / ("mail-v1-%s-%s.db" % (datetime.utcnow().strftime("%Y%m%dT%H%M%S"), uuid.uuid4().hex[:8]))
            target = sqlite3.connect(str(backup))
            try:
                self.conn.backup(target)
            finally:
                target.close()
            os.chmod(backup, 0o600)
        report = {"schema_version": 2, "migrated": legacy, "backup": str(backup) if backup else None,
                  "legacy_rows": 0, "imported": 0, "quarantined": 0}
        with self.atomic():
            sql = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
            for statement in sql.split(";"):
                if statement.strip():
                    self.conn.execute(statement)
            if legacy:
                self.conn.execute("ALTER TABLE mails RENAME TO legacy_mails_v1")
                rows = self.conn.execute("SELECT rowid AS old_rowid,* FROM legacy_mails_v1").fetchall()
                for row in rows:
                    report["legacy_rows"] += 1
                    try:
                        with self.atomic():
                            self._migrate_row(dict(row))
                        report["imported"] += 1
                    except (TriageError, ValueError, TypeError) as exc:
                        self.conn.execute("INSERT INTO migration_issues VALUES(?,?,?)", (row["old_rowid"], str(exc)[:1000], now()))
                        report["quarantined"] += 1
            self.conn.execute("INSERT OR REPLACE INTO meta VALUES('migration_report',?)", (dumps(report),))
        return report

    def _migrate_row(self, row):
        old_id = text(row.get("mid"), "legacy mid", required=True, limit=4000)
        account = row.get("account") or "legacy-unknown"
        timestamp = utc(text(row.get("received"), "legacy received", required=True), self.time_zone)
        rfc = old_id if "@" in old_id and "|" not in old_id and " " not in old_id else ""
        data = {"id": old_id, "message_id": rfc, "account_id": "legacy:" + account,
                "account": account, "mailbox": "legacy-unknown", "sender": row.get("from_name") or "Unknown",
                "subject": row.get("subject") or "", "date_received": timestamp, "date_sent": timestamp,
                "to": [], "cc": [], "references": [], "in_reply_to": []}
        result = self._ingest(data, [], "unknown", legacy_group=(account + ":" + row["thread"]) if row.get("thread") else None)
        thread_id = result["thread_id"]
        self.conn.execute("INSERT OR IGNORE INTO message_aliases VALUES(?,?,?)", (old_id, "legacy:" + account, result["message_id"]))
        priority = choice(row.get("priority") or "normal", PRIORITIES, "legacy priority")
        status = choice(row.get("status") or "todo", STATUSES, "legacy status")
        # Original manual decisions cannot be distinguished from defaults: preserve them.
        self.conn.execute("UPDATE threads SET status=?,status_source='user',priority=?,priority_source='user',category=?,category_source='user',needs_review=1 WHERE id=?",
                          (status, priority, row.get("category") or "Unclassified", thread_id))
        if row.get("summary"):
            message_ids = [r[0] for r in self.conn.execute("SELECT id FROM messages WHERE thread_id=?", (thread_id,))]
            self.conn.execute("INSERT INTO analyses(id,thread_id,revision,basis_hash,basis_json,provider,model,prompt_version,rules_version,summary,notes,decisions_json,questions_json,reply_guidance,priority_reason,evidence_json,context_complete,needs_review,proposed_status,intent,created_at,client_key,payload_hash) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (str(uuid.uuid4()), thread_id, self.thread(thread_id)["revision"], self.basis_hash(thread_id), dumps(message_ids),
                 "legacy", "unknown", "legacy", "legacy", str(row["summary"]), "", "[]", "[]", "", "Imported classification; context must be refreshed.",
                 dumps([result["message_id"]]), 0, 1, None, "unknown", now(), "legacy:" + old_id, fingerprint(row)))
        action = row.get("action") or ""
        if action.strip().casefold() not in ("", "none", "nessuna", "nessuno", "no action"):
            self.conn.execute("INSERT INTO actions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (str(uuid.uuid4()), thread_id, "legacy:" + old_id, action, status, "user", 1, "", None, None, None,
                 dumps([result["message_id"]]), None, now(), now()))

    def thread_id(self, identifier):
        require(isinstance(identifier, str) and identifier, "Thread/message identifier is required.")
        seen = set()
        current = identifier
        while current not in seen:
            seen.add(current)
            if self.conn.execute("SELECT 1 FROM threads WHERE id=?", (current,)).fetchone():
                return current
            row = self.conn.execute("SELECT thread_id FROM thread_aliases WHERE alias=?", (current,)).fetchone()
            if not row:
                break
            current = row[0]
        rows = self.conn.execute("SELECT DISTINCT m.thread_id FROM messages m LEFT JOIN message_aliases a ON a.message_id=m.id LEFT JOIN locations l ON l.message_id=m.id WHERE m.id=? OR m.rfc_id=? OR a.alias=? OR l.source_id=?",
                                 (identifier, mid(identifier), identifier, identifier)).fetchall()
        require(len(rows) == 1, "Identifier has %d matches; use an explicit thread UUID." % len(rows), "NOT_FOUND" if not rows else "AMBIGUOUS")
        return rows[0][0]

    def thread(self, identifier):
        return dict(self.conn.execute("SELECT * FROM threads WHERE id=?", (self.thread_id(identifier),)).fetchone())

    def _new_thread(self, title, timestamp):
        identifier = str(uuid.uuid4())
        self.conn.execute("INSERT INTO threads(id,title,created_at,updated_at,last_activity) VALUES(?,?,?,?,?)", (identifier, title, now(), now(), timestamp))
        return identifier

    def _event(self, thread_id, kind, origin, data):
        self.conn.execute("INSERT INTO events(thread_id,kind,origin,data_json,created_at) VALUES(?,?,?,?,?)", (thread_id, kind, origin, dumps(data), now()))

    def _merge(self, thread_ids):
        ids = sorted(set(self.thread_id(t) for t in thread_ids))
        rows = [self.thread(t) for t in ids]
        winner = min(rows, key=lambda r: (r["created_at"], r["id"]))["id"]
        for loser in ids:
            if loser == winner:
                continue
            a, b = self.thread(winner), self.thread(loser)
            for field in ("status", "priority", "category"):
                source = field + "_source"
                if a[source] != "user" and b[source] == "user":
                    self.conn.execute("UPDATE threads SET %s=?,%s='user' WHERE id=?" % (field, source), (b[field], winner))
            self.conn.execute("UPDATE messages SET thread_id=? WHERE thread_id=?", (winner, loser))
            self.conn.execute("UPDATE header_links SET thread_id=? WHERE thread_id=?", (winner, loser))
            self.conn.execute("UPDATE thread_aliases SET thread_id=? WHERE thread_id=?", (winner, loser))
            for table in ("analyses", "notes", "actions"):
                # Immutable client keys are scoped to their original component; preserve both histories.
                self.conn.execute("UPDATE %s SET client_key=client_key||':merged:'||? WHERE thread_id=? AND client_key IN (SELECT client_key FROM %s WHERE thread_id=?)" % (table, table), (loser, loser, winner))
                self.conn.execute("UPDATE %s SET thread_id=? WHERE thread_id=?" % table, (winner, loser))
            self.conn.execute("UPDATE events SET thread_id=? WHERE thread_id=?", (winner, loser))
            for run in self.conn.execute("SELECT * FROM run_threads WHERE thread_id=?", (loser,)).fetchall():
                self.conn.execute("INSERT OR IGNORE INTO run_threads(run_id,thread_id) VALUES(?,?)", (run["run_id"], winner))
                self.conn.execute("UPDATE run_threads SET enrichment='pending',classification='pending' WHERE run_id=? AND thread_id=?", (run["run_id"], winner))
            self.conn.execute("DELETE FROM run_threads WHERE thread_id=?", (loser,))
            self.conn.execute("INSERT OR REPLACE INTO thread_aliases VALUES(?,?)", (loser, winner))
            self.conn.execute("DELETE FROM threads WHERE id=?", (loser,))
            self.conn.execute("UPDATE threads SET revision=revision+1,needs_review=1,coverage_json='{}',last_activity=MAX(last_activity,?),updated_at=? WHERE id=?", (b["last_activity"], now(), winner))
            self._event(winner, "threads_merged", "system", {"old_id": loser, "manual_conflicts": [f for f in ("status", "priority", "category") if a[f + "_source"] == b[f + "_source"] == "user" and a[f] != b[f]]})
        return winner

    def validate_message(self, value):
        allowed = {"id", "message_id", "account_id", "account", "mailbox", "sender", "subject", "date_received", "date_sent", "to", "cc", "references", "in_reply_to"}
        keys(value, allowed, {"id", "account_id", "account", "mailbox", "sender", "subject", "date_received", "date_sent"})
        value = dict(value)
        for field in ("id", "account_id", "account", "mailbox"):
            text(value[field], field, required=True, limit=4000)
        for field in ("sender", "subject"):
            text(value[field], field, limit=10000)
        value["message_id"] = mid(text(value.get("message_id", ""), "message_id", limit=4000))
        for field in ("to", "cc", "references", "in_reply_to"):
            value[field] = string_list(value.get(field, []), field, limit=1000)
        value["date_received"] = utc(value["date_received"], self.time_zone)
        value["date_sent"] = utc(value["date_sent"], self.time_zone)
        return value

    def ingest(self, messages, own_addresses, roles=None, run_id=None):
        require(isinstance(messages, list) and len(messages) <= 20000, "messages must be a bounded array.")
        normalized = [self.validate_message(m) for m in messages]
        results = []
        with self.atomic():
            for message in normalized:
                role = (roles or {}).get((message["account_id"], message["mailbox"]), "unknown")
                result = self._ingest(message, own_addresses, role)
                results.append(result)
                if run_id:
                    self.conn.execute("INSERT OR IGNORE INTO run_threads(run_id,thread_id) VALUES(?,?)", (run_id, result["thread_id"]))
        return results

    def _ingest(self, m, own_addresses, role, legacy_group=None):
        existing = self.conn.execute("SELECT m.* FROM messages m JOIN locations l ON l.message_id=m.id WHERE l.source_id=? AND l.account_id=? LIMIT 1", (m["id"], m["account_id"])).fetchone()
        if not existing:
            existing = self.conn.execute("SELECT m.* FROM messages m JOIN message_aliases a ON a.message_id=m.id WHERE a.alias=? AND (a.account_id=? OR a.account_id=?) LIMIT 1", (m["id"], m["account_id"], "legacy:" + m["account"])).fetchone()
        if not existing and m.get("message_id"):
            existing = self.conn.execute("SELECT m.* FROM messages m JOIN message_aliases a ON a.message_id=m.id WHERE a.alias=? AND a.account_id=? LIMIT 1", (m["message_id"], "legacy:" + m["account"])).fetchone()
        if existing and existing["rfc_id"] and m.get("message_id") and existing["rfc_id"] != m["message_id"]:
            # Mail can reuse a library locator after reindexing. Keep the old message intact.
            existing = None
        legacy_refresh = bool(existing) and not self.conn.execute("SELECT 1 FROM locations WHERE message_id=? AND account_id NOT LIKE 'legacy:%' LIMIT 1", (existing["id"],)).fetchone()
        collision = False
        if not existing and m.get("message_id"):
            candidates = self.conn.execute("SELECT * FROM messages WHERE rfc_id=?", (m["message_id"],)).fetchall()
            for candidate in candidates:
                if candidate["sender_address"] == email(m["sender"]) and candidate["subject"] == m["subject"] and candidate["sent"] == m["date_sent"]:
                    existing = candidate
                    break
            collision = bool(candidates) and existing is None
        references = set(mid(v) for v in m.get("references", []) if mid(v))
        replies = set(mid(v) for v in m.get("in_reply_to", []) if mid(v))
        if existing:
            references.update(json_load(existing["references_json"], [])); replies.update(json_load(existing["in_reply_to_json"], []))
        link_keys = {"rfc:" + v for v in references | replies}
        if m.get("message_id"):
            link_keys.add("rfc:" + m["message_id"])
        if legacy_group:
            link_keys.add("legacy:" + legacy_group)
        components = {r[0] for key in link_keys for r in self.conn.execute("SELECT thread_id FROM header_links WHERE key=?", (key,))}
        if existing:
            components.add(existing["thread_id"])
        thread_id = self._merge(components) if components else self._new_thread(m["subject"], m["date_sent"])
        for key in link_keys:
            self.conn.execute("INSERT OR REPLACE INTO header_links VALUES(?,?)", (key, thread_id))
        own = {email(a) for a in own_addresses if email(a)}
        sender_address = email(m["sender"])
        direction = "outgoing" if sender_address in own else ("incoming" if own else "unknown")
        stable = {"sender": m["sender"], "subject": m["subject"], "sent": m["date_sent"], "received": m["date_received"],
                  "to": m.get("to", []), "cc": m.get("cc", []), "references": sorted(references), "in_reply_to": sorted(replies), "direction": direction}
        # Received timestamps can differ between account copies. Preserve the canonical timestamp.
        if existing:
            if not legacy_refresh:
                stable["received"] = existing["received"]
            if direction == "unknown":
                stable["direction"] = existing["direction"]
        changed = not existing or existing["metadata_hash"] != fingerprint(stable)
        identifier = existing["id"] if existing else str(uuid.uuid4())
        timestamp = now()
        self.conn.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET thread_id=excluded.thread_id,rfc_id=COALESCE(excluded.rfc_id,messages.rfc_id),received=excluded.received,sent=excluded.sent,sender=excluded.sender,sender_address=excluded.sender_address,subject=excluded.subject,recipients_json=excluded.recipients_json,cc_json=excluded.cc_json,references_json=excluded.references_json,in_reply_to_json=excluded.in_reply_to_json,direction=excluded.direction,metadata_hash=excluded.metadata_hash,updated_at=excluded.updated_at",
            (identifier, thread_id, m.get("message_id") or None, m["sender"], sender_address, m["subject"], stable["received"], m["date_sent"], dumps(stable["to"]), dumps(stable["cc"]), dumps(stable["references"]), dumps(stable["in_reply_to"]), stable["direction"], fingerprint(stable), existing["first_seen"] if existing else timestamp, timestamp))
        if legacy_refresh:
            self.conn.execute("UPDATE locations SET active=0 WHERE message_id=? AND account_id LIKE 'legacy:%'", (identifier,))
        self.conn.execute("UPDATE locations SET active=0 WHERE account_id=? AND source_id=? AND mailbox<>?", (m["account_id"], m["id"], m["mailbox"]))
        delivery = {"sent": "sent", "drafts": "draft", "outbox": "queued"}.get(role, "unknown")
        prior_delivery = [r[0] for r in self.conn.execute("SELECT delivery_state FROM locations WHERE message_id=? AND active=1", (identifier,))]
        if delivery == "sent" and "sent" not in prior_delivery:
            changed = True  # Outbox -> Sent changes reply context even if RFC metadata is identical.
        self.conn.execute("INSERT INTO locations(message_id,account_id,account,source_id,mailbox,direction,delivery_state,first_seen,last_seen) VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(account_id,source_id,mailbox) DO UPDATE SET message_id=excluded.message_id,account=excluded.account,direction=excluded.direction,delivery_state=excluded.delivery_state,active=1,last_seen=excluded.last_seen",
            (identifier, m["account_id"], m["account"], m["id"], m["mailbox"], direction, delivery, timestamp, timestamp))
        self.conn.execute("INSERT OR REPLACE INTO message_aliases VALUES(?,?,?)", (m["id"], m["account_id"], identifier))
        if changed:
            suggested = "todo" if direction == "incoming" else ("waiting" if direction == "outgoing" and delivery == "sent" else None)
            self.conn.execute("UPDATE threads SET revision=revision+1,needs_review=1,suggested_status=?,last_activity=MAX(last_activity,?),updated_at=?,coverage_json='{}' WHERE id=?", (suggested, m["date_sent"], timestamp, thread_id))
            self._event(thread_id, "message_added" if not existing else "metadata_updated", "system", {"message_id": identifier, "direction": direction, "delivery_state": delivery})
        if collision:
            self._event(thread_id, "rfc_id_collision", "system", {"message_id": identifier, "rfc_id": m["message_id"]})
        return {"message_id": identifier, "thread_id": thread_id, "changed": changed, "rfc_collision": collision}

    def basis_hash(self, thread_id):
        rows = self.conn.execute("SELECT id,metadata_hash FROM messages WHERE thread_id=? ORDER BY id", (self.thread_id(thread_id),)).fetchall()
        return fingerprint([dict(r) for r in rows])

    def rules_version(self, profile_hash="none"):
        revision = self.conn.execute("SELECT value FROM meta WHERE key='rules_revision'").fetchone()[0]
        return revision + ":" + profile_hash

    def _evidence(self, thread_id, identifiers):
        values = string_list(identifiers, "evidence", limit=2000)
        allowed = {r[0] for r in self.conn.execute("SELECT id FROM messages WHERE thread_id=?", (thread_id,))}
        require(set(values).issubset(allowed), "Evidence must reference message UUIDs in this conversation.")
        return sorted(set(values))

    def save_analysis(self, identifier, payload, rules_version):
        required = {"expected_revision", "client_key", "provider", "model", "prompt_version", "rules_version", "basis_message_ids", "basis_note_ids", "summary", "priority", "category", "priority_reason", "context_complete", "needs_review"}
        allowed = required | {"notes", "decisions", "open_questions", "reply_guidance", "evidence", "status", "intent", "actions"}
        keys(payload, allowed, required)
        for field in ("client_key", "provider", "model", "prompt_version", "rules_version", "summary", "category", "priority_reason"):
            text(payload[field], field, required=True, limit=20000 if field in ("summary", "priority_reason") else 4000)
        for field in ("notes", "reply_guidance"):
            text(payload.get(field, ""), field, limit=50000)
        for field in ("decisions", "open_questions"):
            string_list(payload.get(field, []), field, limit=100)
        integer(payload["expected_revision"], "expected_revision")
        choice(payload["priority"], PRIORITIES, "priority")
        proposed_status = choice(payload["status"], STATUSES, "status") if "status" in payload else None
        intent = choice(payload.get("intent", "unknown"), ("request", "informational", "reply_sent", "resolved", "unknown"), "intent")
        boolean(payload["context_complete"], "context_complete"); boolean(payload["needs_review"], "needs_review")
        require(payload["rules_version"] == rules_version, "Rules/profile changed; retrieve current context.", "CONFLICT")
        with self.atomic():
            thread_id = self.thread_id(identifier)
            previous = self.conn.execute("SELECT * FROM analyses WHERE thread_id=? AND client_key=?", (thread_id, payload["client_key"])).fetchone()
            if previous:
                require(previous["payload_hash"] == fingerprint(payload), "client_key already identifies different analysis content.", "IDEMPOTENCY_CONFLICT")
                return {"ok": True, "analysis_id": previous["id"], "thread_id": thread_id, "replayed": True,
                        "analysis_revision": previous["revision"], "current_revision": self.thread(thread_id)["revision"],
                        "stale": previous["basis_hash"] != self.basis_hash(thread_id) or previous["revision"] != self.thread(thread_id)["revision"]}
            thread = self.thread(thread_id)
            require(thread["revision"] == payload["expected_revision"], "Conversation changed; refresh its context before saving.", "CONFLICT")
            basis = self._evidence(thread_id, payload["basis_message_ids"])
            evidence = self._evidence(thread_id, payload.get("evidence", basis))
            require(bool(basis), "Analysis requires at least one source message.")
            all_ids = {r[0] for r in self.conn.execute("SELECT id FROM messages WHERE thread_id=?", (thread_id,))}
            basis_notes = string_list(payload["basis_note_ids"], "basis_note_ids", limit=2000)
            all_notes = {r[0] for r in self.conn.execute("SELECT id FROM notes WHERE thread_id=?", (thread_id,))}
            require(set(basis_notes).issubset(all_notes), "Note basis must reference notes in this conversation.")
            coverage = json_load(thread["coverage_json"], {})
            complete = payload["context_complete"] and set(basis) == all_ids and set(basis_notes) == all_notes and coverage.get("complete") is True
            review = payload["needs_review"] or not complete
            analysis_id = str(uuid.uuid4())
            self.conn.execute("INSERT INTO analyses VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (analysis_id, thread_id, thread["revision"], self.basis_hash(thread_id), dumps({"message_ids": basis, "note_ids": sorted(set(basis_notes))}), payload["provider"], payload["model"], payload["prompt_version"], rules_version,
                 payload["summary"], payload.get("notes", ""), dumps(payload.get("decisions", [])), dumps(payload.get("open_questions", [])), payload.get("reply_guidance", ""), payload["priority_reason"], dumps(evidence), int(complete), int(review), proposed_status, intent, now(), payload["client_key"], fingerprint(payload)))
            priority, category, origin, rule_reasons = self.apply_rules(thread_id, payload["priority"], payload["category"])
            if thread["priority_source"] != "user":
                self.conn.execute("UPDATE threads SET priority=?,priority_source=? WHERE id=?", (priority, origin, thread_id))
            if thread["category_source"] != "user":
                self.conn.execute("UPDATE threads SET category=?,category_source=? WHERE id=?", (category, origin, thread_id))
            if proposed_status and not review and thread["status_source"] != "user":
                # The LLM's evidenced intent, not sender direction alone, determines a transition.
                valid = (proposed_status == "todo" and intent == "request") or (proposed_status == "waiting" and intent == "reply_sent") or (proposed_status == "done" and intent == "resolved")
                if valid:
                    self.conn.execute("UPDATE threads SET status=?,status_source='model' WHERE id=?", (proposed_status, thread_id))
            self.conn.execute("UPDATE threads SET needs_review=?,suggested_status=?,updated_at=? WHERE id=?", (int(review), proposed_status, now(), thread_id))
            actions = payload.get("actions", [])
            require(isinstance(actions, list) and len(actions) <= 100, "actions must be a bounded array.")
            for action in actions:
                self._save_action(thread_id, action, "model", analysis_id)
            self._event(thread_id, "analysis_saved", "model", {"analysis_id": analysis_id, "provider": payload["provider"], "model": payload["model"], "rule_reasons": rule_reasons})
            self.conn.execute("UPDATE run_threads SET classification='complete' WHERE thread_id=?", (thread_id,))
            return {"ok": True, "analysis_id": analysis_id, "thread_id": thread_id, "revision": thread["revision"], "context_complete": complete, "needs_review": review, "replayed": False}

    def _save_action(self, thread_id, action, origin, analysis_id=None):
        keys(action, {"id", "client_key", "title", "status", "owner", "due", "time_zone", "evidence"}, {"client_key", "title"})
        key = text(action["client_key"], "action.client_key", required=True, limit=4000)
        title = text(action["title"], "action.title", required=True, limit=10000)
        status = choice(action.get("status", "todo"), STATUSES, "action.status")
        evidence = self._evidence(thread_id, action.get("evidence", []))
        due, due_kind = None, None
        tz = action.get("time_zone", self.time_zone); zone(tz)
        if action.get("due"):
            raw = text(action["due"], "due", required=True, limit=100)
            due = utc(raw, tz); due_kind = "date" if len(raw) == 10 else "instant"
            if due_kind == "date":
                due = raw
        existing = self.conn.execute("SELECT * FROM actions WHERE thread_id=? AND client_key=?", (thread_id, key)).fetchone()
        if action.get("id"):
            existing = self.conn.execute("SELECT * FROM actions WHERE id=? AND thread_id=?", (action["id"], thread_id)).fetchone()
            require(existing is not None, "Action does not belong to this conversation.", "NOT_FOUND")
        if action.get("id") and existing:
            require(existing["client_key"] == key, "Action id/client_key mismatch.", "CONFLICT")
        if existing and existing["user_edited"] and origin != "user":
            return existing["id"]
        if existing:
            status = choice(action.get("status", existing["status"]), STATUSES, "action.status")
            if "due" not in action:
                due, due_kind = existing["due"], existing["due_kind"]
            if "time_zone" not in action:
                tz = existing["time_zone"]
            if "evidence" not in action:
                evidence = json_load(existing["evidence_json"], [])
        if origin == "model":
            require(bool(evidence), "Model-proposed actions require source message evidence.")
        identifier = existing["id"] if existing else str(uuid.uuid4())
        self.conn.execute("INSERT INTO actions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title,status=excluded.status,owner=excluded.owner,due=excluded.due,due_kind=excluded.due_kind,time_zone=excluded.time_zone,evidence_json=excluded.evidence_json,analysis_id=excluded.analysis_id,user_edited=excluded.user_edited,updated_at=excluded.updated_at",
            (identifier, thread_id, existing["client_key"] if existing else key, title, status, origin, int(origin == "user"), text(action.get("owner", existing["owner"] if existing else ""), "owner", limit=4000), due, due_kind, tz, dumps(evidence), analysis_id, existing["created_at"] if existing else now(), now()))
        return identifier

    def add_note(self, identifier, body, origin="user", provider=None, model=None, evidence=None, client_key=None):
        text(body, "body", required=True, limit=50000); choice(origin, ("user", "model"), "origin")
        if origin == "model":
            text(provider, "provider", required=True); text(model, "model", required=True)
        client_key = text(client_key or str(uuid.uuid4()), "client_key", required=True, limit=4000)
        with self.atomic():
            thread_id = self.thread_id(identifier); evidence = self._evidence(thread_id, evidence or [])
            existing = self.conn.execute("SELECT * FROM notes WHERE thread_id=? AND client_key=?", (thread_id, client_key)).fetchone()
            if existing:
                require(existing["body"] == body and existing["origin"] == origin and json_load(existing["evidence_json"], []) == evidence and existing["provider"] == provider and existing["model"] == model, "Note key already refers to different content.", "IDEMPOTENCY_CONFLICT")
                return {"ok": True, "note_id": existing["id"], "thread_id": thread_id, "replayed": True}
            note_id = str(uuid.uuid4())
            self.conn.execute("INSERT INTO notes VALUES(?,?,?,?,?,?,?,?,?)", (note_id, thread_id, body, origin, provider, model, dumps(evidence), now(), client_key))
            self.conn.execute("UPDATE threads SET revision=revision+1,needs_review=1,updated_at=? WHERE id=?", (now(), thread_id))
            self._event(thread_id, "note_added", origin, {"note_id": note_id})
            return {"ok": True, "note_id": note_id, "thread_id": thread_id, "replayed": False}

    def set_state(self, identifier, status=None, priority=None, category=None):
        with self.atomic():
            thread_id = self.thread_id(identifier)
            for field, value, options in (("status", status, STATUSES), ("priority", priority, PRIORITIES), ("category", category, None)):
                if value is not None:
                    choice(value, options, field) if options else text(value, field, required=True, limit=4000)
                    self.conn.execute("UPDATE threads SET %s=?,%s_source='user',updated_at=? WHERE id=?" % (field, field), (value, now(), thread_id))
            require(any(v is not None for v in (status, priority, category)), "Supply status, priority or category.")
            self._event(thread_id, "manual_state", "user", {"status": status, "priority": priority, "category": category})
            return {"ok": True, "thread": self.thread(thread_id)}

    def save_rule(self, value):
        keys(value, {"id", "description", "conditions", "priority", "category", "enabled", "position"}, {"description", "conditions"})
        text(value["description"], "description", required=True, limit=10000)
        conditions = value["conditions"]
        keys(conditions, {"sender", "subject_contains", "account_id"})
        require(bool(conditions), "A rule requires at least one explicit condition.")
        for k, v in conditions.items():
            text(v, k, required=True, limit=4000)
        if conditions.get("sender"):
            require("@" in email(conditions["sender"]), "sender rule must identify an email address.")
        priority = choice(value["priority"], PRIORITIES, "priority") if value.get("priority") else None
        category = text(value["category"], "category", required=True, limit=4000) if value.get("category") else None
        require(priority is not None or category is not None, "A rule must set priority or category.")
        enabled = boolean(value.get("enabled", True), "enabled")
        position = integer(value.get("position", 100), "position", 0, 100000)
        identifier = value.get("id") or str(uuid.uuid4())
        with self.atomic():
            old = self.conn.execute("SELECT * FROM rules WHERE id=?", (identifier,)).fetchone()
            require(not value.get("id") or old is not None, "Rule not found.", "NOT_FOUND")
            self.conn.execute("INSERT INTO rules VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET description=excluded.description,conditions_json=excluded.conditions_json,priority=excluded.priority,category=excluded.category,enabled=excluded.enabled,position=excluded.position,version=rules.version+1,updated_at=excluded.updated_at",
                (identifier, value["description"], dumps(conditions), priority, category, int(enabled), position, 1, old["created_at"] if old else now(), now()))
            self.conn.execute("UPDATE meta SET value=CAST(CAST(value AS INTEGER)+1 AS TEXT) WHERE key='rules_revision'")
            self.conn.execute("UPDATE threads SET needs_review=1")
        return {"ok": True, "rule_id": identifier}

    def apply_rules(self, thread_id, priority, category):
        messages = [dict(r) for r in self.conn.execute("SELECT * FROM messages WHERE thread_id=?", (thread_id,))]
        accounts = {r[0] for r in self.conn.execute("SELECT DISTINCT l.account_id FROM locations l JOIN messages m ON m.id=l.message_id WHERE m.thread_id=?", (thread_id,))}
        matched = []
        for row in self.conn.execute("SELECT * FROM rules WHERE enabled=1 ORDER BY position,id"):
            c = json_load(row["conditions_json"], {})
            if c.get("account_id") and c["account_id"] not in accounts:
                continue
            if any((not c.get("sender") or email(c["sender"]) == m["sender_address"]) and (not c.get("subject_contains") or c["subject_contains"].casefold() in m["subject"].casefold()) for m in messages):
                matched.append(row)
        priorities = [r["priority"] for r in matched if r["priority"]]
        if priorities:
            priority = min([priority] + priorities, key=PRIORITIES.index)
        for row in matched:
            if row["category"]:
                category = row["category"]; break
        return priority, category, "rule" if matched else "model", [r["description"] for r in matched]
