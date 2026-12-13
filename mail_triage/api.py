"""Single API shared by CLI and MCP; no provider-specific LLM calls."""
import json
import os
import uuid
from pathlib import Path
from .bridge import MailBridge
from .common import (PRIORITIES, STATUSES, boolean, choice, dumps, fingerprint, integer,
                     json_load, keys, now, require, text, utc)
from .config import folder_role, load_config
from .publishing import acknowledge, export_data, prepare
from .queries import context, list_threads
from .service import Service
from .storage import Archive
from .orchestration import WorkQueue
from .locking import mail_lock


class Application:
    def __init__(self, root=None, db_path=None, config_path=None, bridge=None, worker_mode=False):
        self.root = Path(root or Path(__file__).resolve().parents[1])
        self.config_path = Path(config_path or os.environ.get("MAIL_TRIAGE_CONFIG") or self.root / "configuration.json")
        self.config = load_config(self.config_path, allow_empty=True)
        self.db = Archive(db_path or os.environ.get("MAIL_TRIAGE_DB") or self.root / "data/mail.db", self.config["time_zone"])
        self.bridge = bridge or MailBridge()
        self.worker_mode = worker_mode
        self._mail_locked = False

    def close(self):
        self.db.close()

    def call(self, operation, args=None):
        args = args or {}
        require(isinstance(args, dict), "Arguments must be an object.")
        if self.worker_mode:
            require(operation in ('work-context','work-heartbeat','work-complete','work-fail'), 'Worker connection only supports assigned jobs.', 'WORKER_SCOPE')
        if operation in ('sync','refresh-thread','reply-draft','open-draft') or (operation == 'work-context' and args.get('refresh', True)):
            if not self._mail_locked:
                with mail_lock(self.db.path):
                    self._mail_locked = True
                    try: return self.call(operation, args)
                    finally: self._mail_locked = False

        # Reload settings/profile on every request; one server can host any model/client.
        self.config = load_config(self.config_path, allow_empty=operation not in ("doctor", "sync", "refresh-thread", "reply-draft", "ingest"))
        self.db.time_zone = self.config["time_zone"]
        service = Service(self.db, self.bridge, self.config)
        version = service.rules_version
        db = self.db
        if operation.startswith('work-'):
            queue = WorkQueue(db, version, self.config['max_workers'])
            if operation == 'work-prepare':
                keys(args, {'run_id','batch_id','max_workers','include_backlog'}, {'run_id'})
                if boolean(args.get('include_backlog', True), 'include_backlog'):
                    require(db.conn.execute('SELECT 1 FROM runs WHERE id=?', (args['run_id'],)).fetchone(), 'Run not found.', 'NOT_FOUND')
                    from .queries import latest_analysis
                    with db.atomic():
                        rows = db.conn.execute("SELECT DISTINCT m.thread_id,l.account_id,l.account FROM messages m JOIN locations l ON l.message_id=m.id WHERE l.active=1 AND l.account_id NOT LIKE 'legacy:%'").fetchall()
                        for row in rows:
                            allowed = any(row['account_id'] == a['id'] if a.get('id') else row['account'] == a['name'] for a in self.config['accounts'])
                            memory = latest_analysis(db, row['thread_id'], version) if allowed else None
                            if allowed and (memory is None or memory['stale']):
                                db.conn.execute('INSERT OR IGNORE INTO run_threads(run_id,thread_id) VALUES(?,?)', (args['run_id'], row['thread_id']))
                return queue.prepare(args['run_id'], args.get('batch_id'), args.get('max_workers'))
            if operation == 'work-status':
                keys(args, {'batch_id','offset','limit'}, {'batch_id'}); return queue.status(**args)
            if operation == 'work-claim':
                keys(args, {'batch_id','worker_id','claim_key','lease_seconds'}, {'batch_id','worker_id','claim_key'}); return queue.claim(**args)
            if operation == 'work-heartbeat':
                keys(args, {'job_id','lease_token','lease_seconds'}, {'job_id','lease_token'}); return queue.heartbeat(**args)
            if operation == 'work-complete':
                keys(args, {'job_id','lease_token','analysis'}, {'job_id','lease_token','analysis'}); return queue.complete(**args)
            if operation == 'work-fail':
                keys(args, {'job_id','lease_token','error','retryable'}, {'job_id','lease_token','error'}); return queue.fail(**args)
            if operation == 'work-retry':
                keys(args, {'job_id'}, {'job_id'}); return queue.retry(**args)
            if operation == 'work-context':
                keys(args, {'job_id','lease_token','refresh','message_offset','limit','history_limit','note_offset','note_limit','action_offset','action_limit'}, {'job_id','lease_token'})
                with db.atomic(): job = queue.owned(args['job_id'], args['lease_token'])
                if boolean(args.get('refresh', True), 'refresh'):
                    result = service.refresh_thread(job['thread_id'])
                else:
                    options = {k:v for k,v in args.items() if k not in ('job_id','lease_token','refresh')}
                    result = context(db, job['thread_id'], version, **options)
                    result['profile'] = self.config.get('_profile_text', '')
                with db.atomic():
                    job = queue.owned(args['job_id'], args['lease_token'])
                    db.conn.execute('UPDATE work_jobs SET revision=?,rules_version=?,updated_at=? WHERE id=?', (result['revision'],version,now(),job['id']))
                result['assignment'] = {'job_id': job['id'], 'thread_id': job['thread_id'], 'analysis_key': 'job:%s:%s' % (job['id'],job['attempts']), 'lease_until': job['lease_until']}
                return result
            require(False, 'Unknown work operation.')
        if operation == 'open-draft':
            keys(args, {'draft_id'}, {'draft_id'})
            text(args['draft_id'], 'draft_id', required=True, limit=200)
            return self.bridge.call('draft-open', ['--draft-id', args['draft_id']], draft=True)
        if operation == "init":
            keys(args, set())
            return {"ok": True, "database": str(db.path), "migration": db.migration}
        if operation == "doctor":
            keys(args, set()); return service.doctor()
        if operation == "sync":
            keys(args, {"run_id", "since"}); return service.sync(**args)
        if operation == "run":
            keys(args, {"run_id"}, {"run_id"}); return service.run_status(args["run_id"])
        if operation == "runs":
            keys(args, {"limit"}); limit = integer(args.get("limit", 20), "limit", 1, 200)
            return {"ok": True, "runs": [dict(r) for r in db.conn.execute("SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", (limit,))]}
        if operation == "refresh-thread":
            keys(args, {"thread_id", "run_id"}, {"thread_id"}); return service.refresh_thread(args["thread_id"], args.get("run_id"))
        if operation == "context":
            keys(args, {"thread_id", "message_offset", "limit", "history_limit", "note_offset", "note_limit", "action_offset", "action_limit"}, {"thread_id"})
            result = context(db, args["thread_id"], version, args.get("message_offset", 0), args.get("limit", 50), args.get("history_limit", 3), args.get("note_offset", 0), args.get("note_limit", 10), args.get("action_offset", 0), args.get("action_limit", 50))
            result["profile"] = self.config.get("_profile_text", "")
            return result
        if operation in ("list", "export"):
            keys(args, {"status", "priority", "since", "query", "account_id", "needs_review", "limit", "offset", "legacy"})
            if "needs_review" in args:
                boolean(args["needs_review"], "needs_review")
            values = {k: v for k, v in args.items() if k != "legacy"}
            if operation == "export":
                return export_data(db, version, self.config, legacy=boolean(args.get("legacy", False), "legacy"), **values)
            return list_threads(db, version, **values)
        if operation == "save-analysis":
            keys(args, {"thread_id", "analysis"}, {"thread_id", "analysis"})
            return db.save_analysis(args["thread_id"], args["analysis"], version)
        if operation == "add-note":
            keys(args, {"thread_id", "body", "origin", "provider", "model", "evidence", "client_key"}, {"thread_id", "body"})
            return db.add_note(args["thread_id"], **{k: v for k, v in args.items() if k != "thread_id"})
        if operation == "set-state":
            keys(args, {"thread_id", "status", "priority", "category"}, {"thread_id"})
            return db.set_state(args["thread_id"], **{k: v for k, v in args.items() if k != "thread_id"})
        if operation == "set-action":
            keys(args, {"thread_id", "action"}, {"thread_id", "action"})
            with db.atomic():
                thread_id = db.thread_id(args["thread_id"])
                identifier = db._save_action(thread_id, args["action"], "user")
                db._event(thread_id, "manual_action", "user", {"action_id": identifier})
            return {"ok": True, "action_id": identifier}
        if operation == "rules":
            keys(args, set())
            rows = [dict(r) for r in db.conn.execute("SELECT * FROM rules ORDER BY position,id")]
            for row in rows:
                row["conditions"] = json_load(row.pop("conditions_json"), {})
            return {"ok": True, "rules_version": version, "rules": rows}
        if operation == "save-rule":
            keys(args, {"rule"}, {"rule"}); return db.save_rule(args["rule"])
        if operation == 'report':
            keys(args, {'open_browser'})
            from .report import generate
            return generate(db, version, self.config, boolean(args.get('open_browser', False), 'open_browser'))
        if operation == "snapshot":
            keys(args, {"publication_id", "legacy", "allow_partial"})
            for key in ("legacy", "allow_partial"):
                if key in args:
                    boolean(args[key], key)
            return prepare(db, version, self.config, **args)
        if operation == "publication":
            keys(args, {"publication_id", "content_hash", "state", "reference", "error"}, {"publication_id", "content_hash", "state"})
            return acknowledge(db, args["publication_id"], args["content_hash"], args["state"], args.get("reference"), args.get("error"))
        if operation == "publications":
            keys(args, {"limit"})
            return {"ok": True, "publications": [dict(r) for r in db.conn.execute("SELECT * FROM publications ORDER BY created_at DESC LIMIT ?", (integer(args.get("limit", 20), "limit", 1, 200),))]}
        if operation == "stats":
            keys(args, set())
            return {"ok": True, "threads": db.conn.execute("SELECT COUNT(*) FROM threads").fetchone()[0],
                    "messages": db.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0],
                    "directions": {r[0]: r[1] for r in db.conn.execute("SELECT direction,COUNT(*) FROM messages GROUP BY direction")},
                    "priorities": {r[0]: r[1] for r in db.conn.execute("SELECT priority,COUNT(*) FROM threads GROUP BY priority")},
                    "statuses": {r[0]: r[1] for r in db.conn.execute("SELECT status,COUNT(*) FROM threads GROUP BY status")},
                    "migration_issues": db.conn.execute("SELECT COUNT(*) FROM migration_issues").fetchone()[0]}
        if operation == "seen":
            keys(args, {"ids"}, {"ids"})
            require(isinstance(args["ids"], list) and all(isinstance(s, str) for s in args["ids"]), "ids must be a string array.")
            found = []
            for identifier in args["ids"]:
                try:
                    thread_id = db.thread_id(identifier)
                    found.append({"id": identifier, "thread_id": thread_id})
                except Exception as exc:
                    if getattr(exc, "code", None) not in ("NOT_FOUND",):
                        raise
            return {"ok": True, "seen": found}
        if operation == "ingest":
            keys(args, {"messages", "own_addresses"}, {"messages", "own_addresses"})
            require(isinstance(args["own_addresses"], list) and all(isinstance(a, str) for a in args["own_addresses"]), "own_addresses must be a string array.")
            require(isinstance(args["messages"], list), "messages must be an array.")
            roles = {}
            for message in args["messages"]:
                require(isinstance(message, dict), "Metadata must be an object.")
                selected = next((a for a in self.config["accounts"] if (message.get("account_id") == a["id"] if a.get("id") else message.get("account") == a["name"])), None)
                require(selected is not None, "Metadata is outside configured accounts.", "SCOPE_VIOLATION")
                role = folder_role(message.get("mailbox", ""), selected.get("folder_roles", {}))
                paths = selected.get("context_mailboxes")
                require(message.get("mailbox") in paths if paths is not None else role not in ("drafts", "trash", "junk"), "Metadata is outside configured folders.", "SCOPE_VIOLATION")
                roles[(message.get("account_id"), message.get("mailbox"))] = role
            return {"ok": True, "results": db.ingest(args["messages"], args["own_addresses"], roles)}
        if operation == "add":
            keys(args, {"rows"}, {"rows"}); return self.legacy_add(args["rows"], version)
        if operation == "reply-draft":
            keys(args, {"thread_id", "body", "reply_all", "from", "client_key", "expected_revision"}, {"thread_id", "body", "client_key", "expected_revision"})
            text(args["body"], "body", required=True, limit=100000); text(args["client_key"], "client_key", required=True, limit=4000)
            boolean(args.get("reply_all", False), "reply_all")
            integer(args["expected_revision"], "expected_revision")
            if args.get("from"):
                text(args["from"], "from", required=True, limit=4000)
            thread_id = db.thread_id(args["thread_id"])
            # Record draft intent before contacting Mail; uncertain create/open is never replayed.
            event_key = "reply-draft:" + args["client_key"]
            prior = db.conn.execute("SELECT 1 FROM events WHERE thread_id=? AND kind=? LIMIT 1", (thread_id, event_key)).fetchone()
            if not prior:
                refreshed = service.refresh_thread(thread_id)
                thread_id = refreshed["thread"]["id"]
                require(db.thread(thread_id)["revision"] == args["expected_revision"], "Conversation changed before drafting. Read refreshed context and revise the reply.", "CONFLICT")
            with db.atomic():
                events = db.conn.execute("SELECT data_json FROM events WHERE thread_id=? AND kind=? ORDER BY id DESC", (thread_id, event_key)).fetchall()
                if events:
                    old = json_load(events[0][0], {})
                    require(old.get("request_hash") == fingerprint(args), "Draft key already used with different content.", "IDEMPOTENCY_CONFLICT")
                    require(old.get("state") == "created", "Draft creation outcome is uncertain; inspect Mail before retrying.", "UNCERTAIN_DRAFT")
                    return {"ok": True, "draft": old["draft"], "replayed": True}
                accounts = self.bridge.resolve_accounts(self.config)
                allowed = {a["id"]: a for a in accounts}
                candidates = db.conn.execute("SELECT m.id,m.direction,m.sent,l.* FROM messages m JOIN locations l ON l.message_id=m.id WHERE m.thread_id=? AND l.active=1 ORDER BY CASE m.direction WHEN 'incoming' THEN 0 ELSE 1 END,m.sent DESC", (thread_id,)).fetchall()
                candidate = next((r for r in candidates if r["account_id"] in allowed and r["mailbox"] in allowed[r["account_id"]]["context_mailboxes"]), None)
                require(candidate is not None, "Refresh/sync first: no authorized original message locator.", "NO_SOURCE_LOCATOR")
                db._event(thread_id, event_key, "user", {"state": "creating", "request_hash": fingerprint(args)})
            command = ["--id", candidate["source_id"], "--body", args["body"]]
            if args.get("reply_all"):
                command.append("--reply-all")
            if args.get("from"):
                text(args["from"], "from", required=True); command += ["--from", args["from"]]
            result = self.bridge.call("draft-create", command, draft=True)
            with db.atomic():
                db._event(thread_id, event_key, "user", {"state": "created", "request_hash": fingerprint(args), "draft": result["draft"]})
            return {"ok": True, "draft": result["draft"], "replayed": False, "note": "Managed local draft only. Open/review it through Apple Bridges; the user sends manually."}
        require(False, "Unknown operation: %s" % operation)

    def legacy_add(self, rows, rules_version):
        rows = rows if isinstance(rows, list) else [rows]
        required = {"mid", "account", "received", "from_name", "subject", "category", "priority", "summary", "action"}
        for row in rows:
            keys(row, required | {"status", "thread"}, required)
            for field in required:
                text(row[field], field, required=field in ("mid", "account", "received", "category", "summary"))
            choice(row["priority"], PRIORITIES, "priority")
            if "status" in row:
                choice(row["status"], STATUSES, "status")
            utc(row["received"], self.config["time_zone"])
        saved = []
        with self.db.atomic():
            for row in rows:
                metadata = {"id": row["mid"], "message_id": row["mid"] if "@" in row["mid"] and "|" not in row["mid"] else "",
                    "account_id": "legacy:" + row["account"], "account": row["account"], "mailbox": "legacy-unknown", "sender": row["from_name"],
                    "subject": row["subject"], "date_received": utc(row["received"], self.config["time_zone"]), "date_sent": utc(row["received"], self.config["time_zone"]), "to": [], "cc": [], "references": [], "in_reply_to": []}
                result = self.db._ingest(metadata, [], "unknown", legacy_group=(row["account"] + ":" + row["thread"]) if row.get("thread") else None)
                thread_id = result["thread_id"]
                basis = [r[0] for r in self.db.conn.execute("SELECT id FROM messages WHERE thread_id=?", (thread_id,))]
                payload = {"expected_revision": self.db.thread(thread_id)["revision"], "client_key": "legacy-api:" + fingerprint(row),
                    "provider": "external", "model": "unspecified", "prompt_version": "legacy-api", "rules_version": rules_version,
                    "basis_message_ids": basis, "basis_note_ids": [n[0] for n in self.db.conn.execute("SELECT id FROM notes WHERE thread_id=?", (thread_id,))], "summary": row["summary"], "priority": row["priority"], "category": row["category"],
                    "priority_reason": "Legacy import; refresh the complete thread.", "context_complete": False, "needs_review": True}
                if row.get("action") and row["action"].casefold() not in ("none", "nessuna"):
                    payload["actions"] = [{"client_key": "legacy:" + row["mid"], "title": row["action"], "evidence": [result["message_id"]]}]
                saved.append(self.db.save_analysis(thread_id, payload, rules_version))
        return {"ok": True, "saved": saved}
