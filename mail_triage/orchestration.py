"""Durable provider-neutral work queue. Models run in the connected clients."""
import hmac
import sqlite3
import uuid
from datetime import timedelta
from .common import dumps, fingerprint, integer, json_load, now, parse_time, require, text
from .queries import latest_analysis

DDL = """
CREATE TABLE IF NOT EXISTS work_batches(
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), max_workers INTEGER NOT NULL,
 created_at TEXT NOT NULL, rules_version TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS work_jobs(
 id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES work_batches(id), thread_id TEXT NOT NULL,
 state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, worker_id TEXT, lease_token TEXT,
 lease_until TEXT, revision INTEGER NOT NULL, rules_version TEXT NOT NULL, analysis_id TEXT,
 result_json TEXT, payload_hash TEXT, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS work_jobs_batch ON work_jobs(batch_id,state);
CREATE UNIQUE INDEX IF NOT EXISTS work_jobs_active_thread ON work_jobs(thread_id) WHERE state='leased';
CREATE TABLE IF NOT EXISTS work_claims(
 claim_key TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES work_jobs(id),
 worker_id TEXT NOT NULL, batch_id TEXT NOT NULL, lease_token TEXT NOT NULL);
"""


class WorkQueue:
    def __init__(self, db, rules_version, max_workers=3):
        self.db, self.conn, self.rules_version = db, db.conn, rules_version
        self.max_workers = integer(max_workers, "max_workers", 1, 8)
        row = self.conn.execute("SELECT value FROM meta WHERE key='orchestration_version'").fetchone()
        if row:
            require(row[0] == '1', "Unsupported work queue schema.", "SCHEMA_VERSION")
            return
        # A feature migration is additive. Keep the v2 archive readable by old clients.
        backup = None
        if self.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]:
            directory = db.path.parent / 'backups'; directory.mkdir(mode=0o700, exist_ok=True)
            backup = directory / ('before-orchestration-' + uuid.uuid4().hex + '.db')
            target = sqlite3.connect(str(backup))
            try: self.conn.backup(target)
            finally: target.close()
            backup.chmod(0o600)
        with db.atomic():
            for statement in DDL.split(';'):
                if statement.strip(): self.conn.execute(statement)
            self.conn.execute("INSERT OR IGNORE INTO meta VALUES('orchestration_version','1')")
            if backup: self.conn.execute("INSERT OR IGNORE INTO meta VALUES('orchestration_backup',?)", (str(backup),))

    def _row(self, job_id):
        row = self.conn.execute('SELECT * FROM work_jobs WHERE id=?', (job_id,)).fetchone()
        require(row is not None, 'Work job not found.', 'NOT_FOUND')
        return dict(row)

    def _reconcile(self):
        stamp = now()
        self.conn.execute("UPDATE work_jobs SET state=CASE WHEN attempts>=3 THEN 'failed' ELSE 'queued' END,lease_token=NULL,lease_until=NULL,error='Worker lease expired',updated_at=? WHERE state='leased' AND lease_until<=?", (stamp, stamp))
        # Thread discovery can merge components after two workers were assigned.
        # Logical IDs intentionally have no FK; aliases survive those merges.
        rows = self.conn.execute("SELECT * FROM work_jobs WHERE state IN ('queued','leased') ORDER BY created_at,id").fetchall()
        active = {}
        for raw in rows:
            row = dict(raw); canonical = self.db.thread_id(row['thread_id'])
            if row['state'] == 'leased':
                other = active.get(canonical) or self.conn.execute("SELECT id FROM work_jobs WHERE thread_id=? AND state='leased' AND id<>?", (canonical, row['id'])).fetchone()
                if other:
                    self.conn.execute("UPDATE work_jobs SET state='superseded',lease_token=NULL,lease_until=NULL,error='Thread merged with another active job',updated_at=? WHERE id=?", (stamp, row['id']))
                    continue
                active[canonical] = row['id']
            self.conn.execute('UPDATE work_jobs SET thread_id=? WHERE id=?', (canonical, row['id']))

    def prepare(self, run_id, batch_id=None, max_workers=None):
        workers = self.max_workers if max_workers is None else integer(max_workers, 'max_workers', 1, self.max_workers)
        identifier = text(batch_id or str(uuid.uuid4()), 'batch_id', required=True, limit=200)
        with self.db.atomic():
            require(self.conn.execute('SELECT 1 FROM runs WHERE id=?', (run_id,)).fetchone(), 'Sync run not found.', 'NOT_FOUND')
            old = self.conn.execute('SELECT * FROM work_batches WHERE id=?', (identifier,)).fetchone()
            require(not old or (old['run_id'] == run_id and old['max_workers'] == workers), 'Batch ID already identifies a different run/configuration.', 'CONFLICT')
            self.conn.execute('INSERT OR IGNORE INTO work_batches VALUES(?,?,?,?,?)', (identifier, run_id, workers, now(), self.rules_version))
            self._reconcile()
            for row in self.conn.execute('SELECT thread_id FROM run_threads WHERE run_id=?', (run_id,)).fetchall():
                tid = self.db.thread_id(row[0]); memory = latest_analysis(self.db, tid, self.rules_version)
                if memory is not None and not memory['stale']: continue
                previous = self.conn.execute('SELECT * FROM work_jobs WHERE batch_id=? AND thread_id=? ORDER BY created_at DESC,id DESC LIMIT 1', (identifier, tid)).fetchone()
                revision = self.db.thread(tid)['revision']
                if previous and (previous['state'] in ('queued','leased') or (previous['revision'] == revision and previous['rules_version'] == self.rules_version)): continue
                self._insert(identifier, tid, revision)
        return self.status(identifier)

    def _insert(self, batch_id, tid, revision):
        identifier = str(uuid.uuid4()); stamp = now()
        self.conn.execute("INSERT INTO work_jobs(id,batch_id,thread_id,state,revision,rules_version,created_at,updated_at) VALUES(?,?,?,'queued',?,?,?,?)", (identifier, batch_id, tid, revision, self.rules_version, stamp, stamp))
        return identifier

    def claim(self, batch_id, worker_id, claim_key, lease_seconds=900):
        text(worker_id, 'worker_id', required=True, limit=200); text(claim_key, 'claim_key', required=True, limit=200)
        integer(lease_seconds, 'lease_seconds', 60, 3600)
        with self.db.atomic():
            self._reconcile()
            batch = self.conn.execute('SELECT * FROM work_batches WHERE id=?', (batch_id,)).fetchone()
            require(batch is not None, 'Batch not found.', 'NOT_FOUND')
            old = self.conn.execute('SELECT * FROM work_claims WHERE claim_key=?', (claim_key,)).fetchone()
            if old:
                require(old['worker_id'] == worker_id and old['batch_id'] == batch_id, 'Claim key reused with different arguments.', 'IDEMPOTENCY_CONFLICT')
                job = self._row(old['job_id'])
                require(job['lease_token'] == old['lease_token'] and job['state'] in ('leased','done','review'), 'Previous claim expired; use a new claim key.', 'LEASE_LOST')
                return self._assignment(job, replayed=True)
            active = self.conn.execute("SELECT COUNT(*) FROM work_jobs WHERE state='leased'").fetchone()[0]
            in_batch = self.conn.execute("SELECT COUNT(*) FROM work_jobs WHERE batch_id=? AND state='leased'", (batch_id,)).fetchone()[0]
            if active >= self.max_workers or in_batch >= batch['max_workers']:
                return {'ok': True, 'job': None, 'reason': 'concurrency_limit'}
            for row in self.conn.execute("SELECT * FROM work_jobs WHERE batch_id=? AND state='queued' ORDER BY created_at,id", (batch_id,)).fetchall():
                tid = self.db.thread_id(row['thread_id']); memory = latest_analysis(self.db, tid, self.rules_version)
                if memory is not None and not memory['stale'] and not memory['needs_review']:
                    self.conn.execute("UPDATE work_jobs SET state='skipped',updated_at=? WHERE id=?", (now(), row['id'])); continue
                if self.conn.execute("SELECT 1 FROM work_jobs WHERE thread_id=? AND state='leased'", (tid,)).fetchone(): continue
                token = uuid.uuid4().hex + uuid.uuid4().hex
                expiry = (parse_time(now()) + timedelta(seconds=lease_seconds)).isoformat()
                self.conn.execute("UPDATE work_jobs SET state='leased',attempts=attempts+1,worker_id=?,lease_token=?,lease_until=?,updated_at=? WHERE id=?", (worker_id, token, expiry, now(), row['id']))
                self.conn.execute('INSERT INTO work_claims VALUES(?,?,?,?,?)', (claim_key, row['id'], worker_id, batch_id, token))
                return self._assignment(self._row(row['id']))
            return {'ok': True, 'job': None, 'reason': 'no_claimable_jobs'}

    def _assignment(self, job, replayed=False):
        return {'ok': True, 'replayed': replayed, 'job': {k: job[k] for k in ('id','batch_id','thread_id','state','worker_id','lease_token','lease_until')},
                'analysis_key': 'job:%s:%s' % (job['id'], job['attempts']),
                'instructions': 'Process only this assigned conversation. Use work-context, heartbeat, complete/fail. Never create drafts, send, publish, or change user overrides. Keep mail bodies out of the parent response.'}

    def owned(self, job_id, lease_token, completed=False):
        text(lease_token, 'lease_token', required=True, limit=200)
        self._reconcile(); row = self._row(job_id)
        require(row['lease_token'] and hmac.compare_digest(row['lease_token'], lease_token), 'Lease no longer belongs to this worker.', 'LEASE_LOST')
        require(row['state'] == 'leased' or (completed and row['state'] in ('done','review')), 'Job is not active.', 'LEASE_LOST')
        return row

    def heartbeat(self, job_id, lease_token, lease_seconds=900):
        integer(lease_seconds, 'lease_seconds', 60, 3600)
        with self.db.atomic():
            self.owned(job_id, lease_token)
            expiry = (parse_time(now()) + timedelta(seconds=lease_seconds)).isoformat()
            self.conn.execute('UPDATE work_jobs SET lease_until=?,updated_at=? WHERE id=?', (expiry, now(), job_id))
        return {'ok': True, 'lease_until': expiry}

    def complete(self, job_id, lease_token, analysis):
        with self.db.atomic():
            row = self.owned(job_id, lease_token, completed=True)
            if row['state'] in ('done','review'):
                require(row['payload_hash'] == fingerprint(analysis), 'Job already completed with different content.', 'IDEMPOTENCY_CONFLICT')
                return {**json_load(row['result_json'], {}), 'replayed': True}
            require(isinstance(analysis, dict) and analysis.get('client_key') == 'job:%s:%s' % (job_id, row['attempts']), 'Use the analysis_key returned by work-claim.')
            result = self.db.save_analysis(row['thread_id'], analysis, self.rules_version)
            state = 'review' if result['needs_review'] else 'done'
            self.conn.execute('UPDATE work_jobs SET state=?,revision=?,rules_version=?,analysis_id=?,result_json=?,payload_hash=?,updated_at=? WHERE id=?', (state, result['revision'], self.rules_version, result['analysis_id'], dumps(result), fingerprint(analysis), now(), job_id))
        return {**result, 'job_state': state}

    def fail(self, job_id, lease_token, error, retryable=False):
        text(error, 'error', required=True, limit=2000)
        require(type(retryable) is bool, 'retryable must be boolean.')
        with self.db.atomic():
            row = self.owned(job_id, lease_token)
            state = 'queued' if retryable and row['attempts'] < 3 else 'failed'
            self.conn.execute('UPDATE work_jobs SET state=?,lease_token=NULL,lease_until=NULL,error=?,updated_at=? WHERE id=?', (state, error, now(), job_id))
        return {'ok': True, 'state': state}

    def retry(self, job_id):
        with self.db.atomic():
            row = self._row(job_id)
            require(row['state'] in ('failed','review','superseded'), 'Only failed/review/superseded jobs can be retried.')
            tid = self.db.thread_id(row['thread_id'])
            identifier = self._insert(row['batch_id'], tid, self.db.thread(tid)['revision'])
        return {'ok': True, 'job_id': identifier}

    def status(self, batch_id, offset=0, limit=50):
        integer(offset, 'offset', 0, 1000000); integer(limit, 'limit', 1, 200)
        with self.db.atomic():
            self._reconcile()
            batch = self.conn.execute('SELECT * FROM work_batches WHERE id=?', (batch_id,)).fetchone()
            require(batch is not None, 'Batch not found.', 'NOT_FOUND')
            counts = {r[0]: r[1] for r in self.conn.execute('SELECT state,COUNT(*) FROM work_jobs WHERE batch_id=? GROUP BY state', (batch_id,))}
            rows = [dict(r) for r in self.conn.execute('SELECT id,thread_id,state,attempts,worker_id,lease_until,analysis_id,error FROM work_jobs WHERE batch_id=? ORDER BY created_at,id LIMIT ? OFFSET ?', (batch_id, limit, offset))]
        total = sum(counts.values())
        return {'ok': True, 'batch': dict(batch), 'counts': counts, 'jobs': rows,
                'finished': not counts.get('queued') and not counts.get('leased'),
                'needs_attention': bool(counts.get('failed') or counts.get('review') or counts.get('superseded')),
                'next_offset': offset + limit if offset + len(rows) < total else None}
