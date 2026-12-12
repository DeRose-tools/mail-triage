"""Immutable dashboard snapshots; upload acknowledgement is a separate operation."""
import json
import os
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from .common import dumps, fingerprint, json_load, now, require, text
from .queries import list_threads


def export_data(db, rules_version, config, legacy=False, **filters):
    all_rows, offset = [], 0
    filters.pop("limit", None); filters.pop("offset", None)
    while True:
        page = list_threads(db, rules_version, limit=200, offset=offset, **filters)
        all_rows.extend(page["threads"])
        if page["next_offset"] is None:
            break
        offset = page["next_offset"]
    for row in all_rows:
        dt = datetime.fromisoformat(row["last_activity"].replace("Z", "+00:00")).astimezone(ZoneInfo(config["time_zone"]))
        row["date"], row["time"] = dt.date().isoformat(), dt.strftime("%H:%M")
        row["action"] = "; ".join(a["title"] for a in row["actions"] if a["status"] != "done") or "None"
        row["accounts"] = sorted({l["account"] for l in row["locations"]})
    if legacy:
        return all_rows
    run = db.conn.execute("SELECT * FROM runs ORDER BY started_at DESC,id DESC LIMIT 1").fetchone()
    run = dict(run) if run else None
    if run:
        run["errors"] = json_load(run.pop("errors_json"), [])
    return {"schema_version": 2, "generated_at": now(), "time_zone": config["time_zone"],
            "last_run": run, "threads": all_rows, "thread_count": len(all_rows),
            "coverage": {"incomplete_threads": sum(r["coverage"].get("complete") is not True for r in all_rows),
                         "stale_memories": sum(r["memory_stale"] for r in all_rows),
                         "needs_review": sum(r["needs_review"] for r in all_rows)},
            "migration": json_load(db.conn.execute("SELECT value FROM meta WHERE key='migration_report'").fetchone()[0], {})}


def prepare(db, rules_version, config, publication_id=None, legacy=None, allow_partial=False):
    identifier = publication_id or str(uuid.uuid4())
    try:
        uuid.UUID(identifier)
    except (ValueError, TypeError, AttributeError):
        require(False, "publication_id must be a UUID.")
    old = db.conn.execute("SELECT * FROM publications WHERE id=?", (identifier,)).fetchone()
    directory = db.path.parent / "outbox"
    path = directory / (identifier + ".json")
    if old:
        require(path.is_file() and fingerprint(json.loads(path.read_text(encoding="utf-8"))) == old["content_hash"], "Snapshot is missing or changed; prepare a new publication.", "SNAPSHOT_CHANGED")
        return {"ok": True, "publication": dict(old), "path": str(path), "replayed": True}
    run = db.conn.execute("SELECT * FROM runs ORDER BY started_at DESC,id DESC LIMIT 1").fetchone()
    if run and json_load(run["errors_json"], []):
        require(allow_partial, "Latest discovery run failed/was partial. Resolve it or explicitly request a partial dashboard.", "PARTIAL_RUN")
    legacy = config["dashboard_format"] == "legacy" if legacy is None else legacy
    data = export_data(db, rules_version, config, legacy=legacy)
    digest = fingerprint(data)
    directory.mkdir(mode=0o700, exist_ok=True)
    # Publish a fully written file with an exclusive hard link; never overwrite a snapshot.
    fd, temporary = tempfile.mkstemp(prefix=".snapshot-", dir=str(directory))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(dumps(data) + "\n"); file.flush(); os.fsync(file.fileno())
        os.link(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    with db.atomic():
        db.conn.execute("INSERT INTO publications VALUES(?,?, 'ready',?,?,NULL,NULL,NULL,?)", (identifier, run["id"] if run else None, digest, now(), "legacy" if legacy else "v2"))
    return {"ok": True, "publication": dict(db.conn.execute("SELECT * FROM publications WHERE id=?", (identifier,)).fetchone()),
            "path": str(path), "replayed": False}


def acknowledge(db, identifier, content_hash, state, reference=None, error=None):
    require(state in ("published", "failed"), "state must be published or failed.")
    if state == "published":
        text(reference, "artifact_reference", required=True, limit=4000)
    else:
        text(error, "error", required=True, limit=4000)
    with db.atomic():
        row = db.conn.execute("SELECT * FROM publications WHERE id=?", (identifier,)).fetchone()
        require(row is not None, "Publication not found.", "NOT_FOUND")
        require(row["content_hash"] == content_hash, "Upload acknowledgement must match this immutable snapshot.", "CONFLICT")
        require(not (row["state"] == "published" and state == "failed"), "A published snapshot cannot be marked failed.", "CONFLICT")
        db.conn.execute("UPDATE publications SET state=?,published_at=?,artifact_reference=?,error=? WHERE id=?", (state, now() if state == "published" else None, reference, error, identifier))
        if state == "published" and row["run_id"]:
            db.conn.execute("UPDATE runs SET status='published' WHERE id=?", (row["run_id"],))
    return {"ok": True, "publication": dict(db.conn.execute("SELECT * FROM publications WHERE id=?", (identifier,)).fetchone())}
