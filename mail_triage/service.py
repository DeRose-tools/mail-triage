"""Resumable intake and ephemeral, bidirectional Mail context. No embedded LLM."""
import uuid
from datetime import datetime, timedelta, timezone
from .common import TriageError, dumps, email, fingerprint, json_load, now, parse_time, require, short_error, utc
from .queries import context, latest_analysis

MESSAGE_KEYS = {"id", "message_id", "account_id", "account", "mailbox", "sender", "subject", "date_received", "date_sent", "to", "cc", "references", "in_reply_to"}


class Service:
    def __init__(self, db, bridge, config):
        self.db, self.bridge, self.config = db, bridge, config

    @property
    def rules_version(self):
        return self.db.rules_version(self.config.get("_profile_hash", "none"))

    def doctor(self):
        accounts = self.bridge.resolve_accounts(self.config)
        return {"ok": True, "schema_version": 2, "accounts": [{"id": a["id"], "name": a["name"],
                "mailboxes": a["mailboxes"], "context_mailboxes": a["context_mailboxes"], "roles": a["roles"],
                "owner_addresses_known": bool(a["email_addresses"]), "sent_folder_detected": "sent" in a["roles"].values()} for a in accounts],
                "llm_mode": "external MCP/CLI client", "body_storage": False, "memory_storage": True}

    def normalize_bridge(self, messages, accounts, context_scope=False):
        require(isinstance(messages, list), "Bridge messages must be an array.", "INVALID_BRIDGE_RESULT")
        by_id = {a["id"]: a for a in accounts}
        output = []
        for message in messages:
            require(isinstance(message, dict) and message.get("account_id") in by_id, "Bridge returned a message outside authorized accounts.", "SCOPE_VIOLATION")
            account = by_id[message["account_id"]]
            paths = account["context_mailboxes" if context_scope else "mailboxes"]
            # Native thread queries include their seed even when the scope is another
            # allowed account. It is still checked against that seed account's scope.
            require(message.get("mailbox") in paths, "Bridge returned a message outside configured folders.", "SCOPE_VIOLATION")
            output.append({k: v for k, v in message.items() if k in MESSAGE_KEYS})
        return output

    def sync(self, run_id=None, since=None):
        accounts = self.bridge.resolve_accounts(self.config)
        clean_config = {k: v for k, v in self.config.items() if not k.startswith("_")}
        signature = fingerprint({"config": clean_config, "resolved": [{"id": a["id"], "mailboxes": a["mailboxes"]} for a in accounts]})
        with self.db.atomic():
            if run_id:
                run = self.db.conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
                require(run is not None, "Run not found.", "NOT_FOUND")
                require(run["config_hash"] == signature, "Configuration changed; start a new run.", "CONFLICT")
                snapshot = run["started_at"]
                self.db.conn.execute("UPDATE runs SET status='collecting',errors_json='[]' WHERE id=?", (run_id,))
            else:
                run_id, snapshot = str(uuid.uuid4()), now()
                self.db.conn.execute("INSERT INTO runs(id,status,config_hash,started_at) VALUES(?,'collecting',?,?)", (run_id, signature, snapshot))
            for account in accounts:
                scope_key = fingerprint({"account_id": account["id"], "mailboxes": account["mailboxes"]})
                if self.db.conn.execute("SELECT 1 FROM run_scopes WHERE run_id=? AND scope_key=?", (run_id, scope_key)).fetchone():
                    continue
                checkpoint = self.db.conn.execute("SELECT watermark FROM checkpoints WHERE scope_key=?", (scope_key,)).fetchone()
                lower = parse_time(since, self.config["time_zone"]) if since else (parse_time(checkpoint[0]) - timedelta(hours=self.config["overlap_hours"]) if checkpoint else parse_time(snapshot) - timedelta(days=self.config["initial_days"]))
                self.db.conn.execute("INSERT INTO run_scopes(run_id,scope_key,account_id,account,mailboxes_json,since_at,until_at,status) VALUES(?,?,?,?,?,?,?,'pending')",
                    (run_id, scope_key, account["id"], account["name"], dumps(account["mailboxes"]), utc(lower.isoformat()), snapshot))
        roles = {(a["id"], p): role for a in accounts for p, role in a["roles"].items()}
        own = [address for a in accounts for address in a["email_addresses"]]
        errors = []
        for account in accounts:
            scope_key = fingerprint({"account_id": account["id"], "mailboxes": account["mailboxes"]})
            scope = self.db.conn.execute("SELECT * FROM run_scopes WHERE run_id=? AND scope_key=?", (run_id, scope_key)).fetchone()
            if scope["status"] == "complete":
                continue
            offset, pages, found, terminal, limited = 0, 0, 0, False, False
            try:
                # Restart failed scopes from zero. Live mailbox offsets are not durable cursors.
                while pages < self.config["max_pages"]:
                    date = parse_time(scope["since_at"]).astimezone(__import__('zoneinfo').ZoneInfo(self.config["time_zone"])).date().isoformat()
                    page = self.bridge.search(account, date, offset, self.config)
                    normalized = self.normalize_bridge(page.get("messages"), accounts)
                    # Normalize before comparing timestamps, even when a test/provider has offsets.
                    selected = [m for m in normalized if parse_time(scope["since_at"]) <= parse_time(m["date_received"]) <= parse_time(snapshot)]
                    self.db.ingest(selected, own, roles, run_id)
                    pages += 1; found += len(selected); limited |= bool(page.get("scan_limited"))
                    next_offset = page.get("next_offset")
                    with self.db.atomic():
                        self.db.conn.execute("UPDATE run_scopes SET pages=?,found=?,status='collecting' WHERE run_id=? AND scope_key=?", (pages, found, run_id, scope_key))
                    if next_offset is None:
                        require(page.get("has_more") is not True, "Bridge pagination is inconsistent.", "INVALID_BRIDGE_RESULT")
                        terminal = True; break
                    require(type(next_offset) is int and next_offset > offset, "Bridge returned a non-advancing page cursor.", "INVALID_BRIDGE_RESULT")
                    offset = next_offset
                require(terminal and not limited, "Discovery is incomplete (scan/page limit). Narrow the date range or increase configured limits; checkpoint was not advanced.", "INCOMPLETE_SCAN")
                with self.db.atomic():
                    self.db.conn.execute("INSERT INTO checkpoints VALUES(?,?,?,?,?) ON CONFLICT(scope_key) DO UPDATE SET watermark=MAX(checkpoints.watermark,excluded.watermark),run_id=excluded.run_id",
                        (scope_key, account["id"], dumps(account["mailboxes"]), snapshot, run_id))
                    self.db.conn.execute("UPDATE run_scopes SET status='complete',error_json=NULL WHERE run_id=? AND scope_key=?", (run_id, scope_key))
            except Exception as exc:
                error = short_error(exc); errors.append({"account_id": account["id"], **error})
                with self.db.atomic():
                    self.db.conn.execute("UPDATE run_scopes SET status='failed',error_json=? WHERE run_id=? AND scope_key=?", (dumps(error), run_id, scope_key))
        with self.db.atomic():
            self.db.conn.execute("UPDATE runs SET status=?,completed_at=?,errors_json=? WHERE id=?", ("partial" if errors else "awaiting_analysis", now(), dumps(errors), run_id))
        return self.run_status(run_id)

    def run_status(self, run_id):
        raw = self.db.conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        require(raw is not None, "Run not found.", "NOT_FOUND")
        run = dict(raw); run["errors"] = json_load(run.pop("errors_json"), [])
        scopes = [dict(r) for r in self.db.conn.execute("SELECT * FROM run_scopes WHERE run_id=?", (run_id,))]
        for scope in scopes:
            scope["mailboxes"] = json_load(scope.pop("mailboxes_json"), []); scope["error"] = json_load(scope.pop("error_json"), None)
        pending, review = [], []
        for row in self.db.conn.execute("SELECT thread_id FROM run_threads WHERE run_id=? ORDER BY thread_id", (run_id,)):
            memory = latest_analysis(self.db, row[0], self.rules_version)
            if memory is None or memory["stale"]:
                pending.append(row[0])
            if memory is None or memory["stale"] or memory["needs_review"] or self.db.thread(row[0])["needs_review"]:
                review.append(row[0])
        return {"ok": True, "run": run, "scopes": scopes, "pending_threads": pending, "review_threads": review,
                "complete": not run["errors"] and not pending, "publication_separate": True}

    def refresh_thread(self, identifier, run_id=None):
        accounts = self.bridge.resolve_accounts(self.config)
        allowed = {a["id"]: a for a in accounts}
        original = self.db.thread_id(identifier)
        sources = self.db.conn.execute("SELECT l.* FROM locations l JOIN messages m ON m.id=l.message_id WHERE m.thread_id=? AND l.active=1 ORDER BY l.last_seen DESC", (original,)).fetchall()
        seeds = [(s["source_id"], self.db.conn.execute("SELECT rfc_id FROM messages WHERE id=?", (s["message_id"],)).fetchone()[0]) for s in sources if s["account_id"] in allowed and s["mailbox"] in allowed[s["account_id"]]["context_mailboxes"]]
        require(seeds, "No current locator in authorized account folders; sync first or rebind a legacy record.", "NO_SOURCE_LOCATOR")
        roles = {(a["id"], p): role for a in accounts for p, role in a["roles"].items()}
        own = [address for a in accounts for address in a["email_addresses"]]
        covered = {a["id"]: set() for a in accounts}; queue = list(dict.fromkeys(seeds)); visited_jobs = set()
        bodies, errors, warnings = {}, [], []
        limited, truncated, jobs = False, False, 0
        while queue and jobs < self.config["thread_limit"]:
            source_id, rfc = queue.pop(0)
            token = rfc or "source:" + source_id
            for account in accounts:
                job = (token, account["id"])
                if token in covered[account["id"]] or job in visited_jobs:
                    continue
                visited_jobs.add(job); jobs += 1
                if jobs > self.config["thread_limit"]:
                    limited = True; break
                offset, terminal = 0, False
                try:
                    for _ in range(self.config["max_pages"]):
                        page = self.bridge.thread(source_id, account, offset, self.config)
                        raw = page.get("messages")
                        normalized = self.normalize_bridge(raw, accounts, context_scope=True)
                        results = self.db.ingest(normalized, own, roles, run_id)
                        limited |= bool(page.get("scan_limited"))
                        for source, result in zip(raw, results):
                            # Raw bodies live only in this request, not in SQLite, files or logs.
                            if "body" in source:
                                candidate = {"message_id": result["message_id"], "body": source["body"], "body_truncated": bool(source.get("body_truncated")), "body_characters": source.get("body_characters", len(source["body"]))}
                                old = bodies.get(result["message_id"])
                                if old is None or (old["body_truncated"] and not candidate["body_truncated"]):
                                    bodies[result["message_id"]] = candidate
                            linked = set(source.get("references", [])) | set(source.get("in_reply_to", []))
                            if source.get("message_id"):
                                linked.add(source["message_id"])
                            covered[account["id"]].update(linked)
                            queue.append((source["id"], source.get("message_id") or None))
                        warnings.extend(page.get("warnings", []))
                        next_offset = page.get("next_offset")
                        if next_offset is None:
                            require(page.get("has_more") is not True, "Inconsistent thread pagination.", "INVALID_BRIDGE_RESULT")
                            terminal = True; break
                        require(type(next_offset) is int and next_offset > offset, "Non-advancing thread cursor.", "INVALID_BRIDGE_RESULT")
                        offset = next_offset
                    require(terminal, "Thread page limit reached.", "INCOMPLETE_THREAD")
                    covered[account["id"]].add(token)
                except Exception as exc:
                    errors.append({"account_id": account["id"], "source_id": source_id, **short_error(exc)})
        if queue:
            # Duplicate queued seeds are harmless; unresolved jobs indicate a bounded traversal.
            limited |= any(any((rfc or "source:" + source) not in covered[a["id"]] for a in accounts) for source, rfc in queue)
        thread_id = self.db.thread_id(original)
        records = [dict(r) for r in self.db.conn.execute("SELECT * FROM messages WHERE thread_id=?", (thread_id,))]
        present = {r["rfc_id"] for r in records if r["rfc_id"]}
        referenced = {ref for r in records for ref in json_load(r["references_json"], []) + json_load(r["in_reply_to_json"], [])}
        missing = sorted(referenced - present)
        missing_bodies = [r["id"] for r in records if r["id"] not in bodies]
        truncated = any(b["body_truncated"] for b in bodies.values())
        collision = self.db.conn.execute("SELECT 1 FROM events WHERE thread_id=? AND kind='rfc_id_collision' LIMIT 1", (thread_id,)).fetchone() is not None
        complete = not (limited or truncated or errors or missing or missing_bodies or collision or any(not r["rfc_id"] for r in records))
        coverage = {"complete": complete, "scan_limited": limited, "bodies_complete": not truncated and not missing_bodies,
                    "missing_message_ids": missing, "missing_body_ids": missing_bodies, "rfc_collision": collision,
                    "errors": errors, "warnings": sorted(set(warnings)), "accounts": list(allowed), "refreshed_at": now(),
                    "basis_hash": self.db.basis_hash(thread_id)}
        with self.db.atomic():
            self.db.conn.execute("UPDATE threads SET coverage_json=?,needs_review=CASE WHEN ?=0 THEN 1 ELSE needs_review END WHERE id=?", (dumps(coverage), int(complete), thread_id))
            if run_id:
                self.db.conn.execute("INSERT OR IGNORE INTO run_threads(run_id,thread_id) VALUES(?,?)", (run_id, thread_id))
                self.db.conn.execute("UPDATE run_threads SET enrichment=?,error_json=? WHERE run_id=? AND thread_id=?", ("complete" if complete else "partial", dumps(errors), run_id, thread_id))
        result = context(self.db, thread_id, self.rules_version)
        # Bound transient bodies explicitly without misrepresenting reply context coverage.
        transient, used = [], 0
        for row in sorted(records, key=lambda r: (r["sent"], r["id"])):
            if row["id"] not in bodies:
                continue
            body = dict(bodies[row["id"]]); allowance = max(0, 150000 - used)
            if len(body["body"]) > allowance:
                body["body"] = body["body"][:allowance]; body["body_truncated"] = True
            used += len(body["body"]); transient.append(body)
        transport_cut = any(b["body_truncated"] for b in transient)
        if transport_cut and coverage["complete"]:
            coverage["complete"] = False; coverage["bodies_complete"] = False; coverage["transport_truncated"] = True
            with self.db.atomic():
                self.db.conn.execute("UPDATE threads SET coverage_json=?,needs_review=1 WHERE id=?", (dumps(coverage), thread_id))
            result["thread"]["coverage"] = coverage
        result["fresh_bodies"] = transient; result["fresh_context_complete"] = complete and not transport_cut
        result["profile"] = self.config.get("_profile_text", "")
        return result
