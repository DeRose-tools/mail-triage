#!/usr/bin/env python3
"""mail-triage: local archive of classified emails. Standard library only (Python 3.8+)."""
import json
import os
import sqlite3
import sys
from pathlib import Path

DB = Path(os.environ.get("MAIL_TRIAGE_DB") or Path(__file__).resolve().parent / "data" / "mail.db")
PRIORITIES = ("urgent", "important", "normal", "low")
STATUSES = ("todo", "waiting", "done")
FIELDS = ("mid", "account", "received", "from_name", "subject", "category",
          "priority", "summary", "action", "status", "thread")
PRIORITY_ORDER = "CASE priority WHEN 'urgent' THEN 0 WHEN 'important' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END"

SCHEMA = """
CREATE TABLE IF NOT EXISTS mails(
  mid TEXT PRIMARY KEY, account TEXT, received TEXT, from_name TEXT, subject TEXT,
  category TEXT,
  priority TEXT CHECK(priority IN ('urgent','important','normal','low')),
  summary TEXT, action TEXT,
  status TEXT NOT NULL DEFAULT 'todo' CHECK(status IN ('todo','waiting','done')),
  thread TEXT, updated TEXT DEFAULT (datetime('now')));
CREATE INDEX IF NOT EXISTS idx_mails_received ON mails(received);
"""

USAGE = """usage: triage.py <command>
  init                          create the database
  add                           store classified emails (JSON on stdin: object or array)
  seen <mid>...                 print the IDs already stored
  list [--status S] [--priority P] [--since YYYY-MM-DD]
  export [--status S] [--priority P] [--since YYYY-MM-DD]   JSON for the dashboard
  set-status <mid> <todo|waiting|done>
  stats                         count by priority
Database: data/mail.db (or the MAIL_TRIAGE_DB variable)"""


def fail(msg):
    print(msg, file=sys.stderr)
    sys.exit(1)


def connect():
    DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB))
    conn.row_factory = sqlite3.Row
    # TRUNCATE empties the journal instead of deleting it, so it also works in folders where deleting files is blocked.
    conn.execute("PRAGMA journal_mode=TRUNCATE")
    conn.executescript(SCHEMA)
    return conn


def check(value, allowed, what):
    if value not in allowed:
        fail("invalid %s: %s (%s)" % (what, value, "|".join(allowed)))
    return value


def parse_filters(args):
    where, params = ["1"], []
    for i in range(0, len(args), 2):
        opt = args[i]
        if i + 1 >= len(args):
            fail("option without a value: %s" % opt)
        val = args[i + 1]
        if opt == "--status":
            where.append("status = ?")
            params.append(check(val, STATUSES, "status"))
        elif opt == "--priority":
            where.append("priority = ?")
            params.append(check(val, PRIORITIES, "priority"))
        elif opt == "--since":
            where.append("received >= ?")
            params.append(val)
        else:
            fail("unknown option: %s" % opt)
    return " AND ".join(where), params


def scalar(v):
    return v if isinstance(v, (str, int, float, type(None))) else json.dumps(v, ensure_ascii=False)


def cmd_init(args):
    connect()
    print("database ready: %s" % DB)


def cmd_add(args):
    raw = sys.stdin.read().strip()
    if not raw:
        fail("add: no JSON on stdin")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        fail("add: invalid JSON (%s)" % e)
    rows = data if isinstance(data, list) else [data]
    conn = connect()
    sql = ("INSERT INTO mails(%s) VALUES(%s) ON CONFLICT(mid) DO UPDATE SET "
           "account=excluded.account, received=excluded.received, from_name=excluded.from_name, "
           "subject=excluded.subject, category=excluded.category, priority=excluded.priority, "
           "summary=excluded.summary, action=excluded.action, thread=excluded.thread, "
           "updated=datetime('now')") % (",".join(FIELDS), ",".join("?" * len(FIELDS)))
    n = 0
    with conn:  # one transaction: if any row is invalid, nothing is saved
        for r in rows:
            if not isinstance(r, dict) or not r.get("mid"):
                fail("add: every item needs a non-empty 'mid'")
            if r.get("priority") is not None:
                check(r["priority"], PRIORITIES, "priority")
            if r.get("status") is not None:
                check(r["status"], STATUSES, "status")
            vals = [scalar(r.get(f)) for f in FIELDS]
            vals[FIELDS.index("status")] = r.get("status") or "todo"
            conn.execute(sql, vals)
            n += 1
    print("%d rows saved" % n)


def cmd_seen(args):
    conn = connect()
    for m in args:
        row = conn.execute("SELECT mid FROM mails WHERE mid = ?", (m,)).fetchone()
        if row:
            print(row["mid"])


def cmd_list(args):
    where, params = parse_filters(args)
    cols = ["priority", "received", "from_name", "subject", "category", "status"]
    rows = connect().execute(
        "SELECT priority, substr(received,1,16) AS received, from_name, subject, category, status "
        "FROM mails WHERE %s ORDER BY %s, received DESC" % (where, PRIORITY_ORDER), params).fetchall()
    if not rows:
        return
    table = [["" if r[c] is None else str(r[c]) for c in cols] for r in rows]
    widths = [max([len(c)] + [len(t[i]) for t in table]) for i, c in enumerate(cols)]
    print("  ".join(c.ljust(w) for c, w in zip(cols, widths)))
    print("  ".join("-" * w for w in widths))
    for t in table:
        print("  ".join(v.ljust(w) for v, w in zip(t, widths)))


def cmd_export(args):
    where, params = parse_filters(args)
    rows = connect().execute(
        "SELECT mid AS id, substr(received,1,10) AS date, substr(received,12,5) AS time, "
        "from_name, subject, category, priority, summary, action, status "
        "FROM mails WHERE %s ORDER BY received DESC" % where, params).fetchall()
    print("[" + ",\n".join(json.dumps(dict(r), ensure_ascii=False) for r in rows) + "]")


def cmd_set_status(args):
    if len(args) != 2:
        fail("usage: triage.py set-status <mid> <todo|waiting|done>")
    status = check(args[1], STATUSES, "status")
    conn = connect()
    with conn:
        cur = conn.execute("UPDATE mails SET status = ?, updated = datetime('now') WHERE mid = ?",
                           (status, args[0]))
    print("%d rows updated" % cur.rowcount)


def cmd_stats(args):
    rows = connect().execute(
        "SELECT priority, COUNT(*) AS n FROM mails GROUP BY priority ORDER BY %s" % PRIORITY_ORDER).fetchall()
    if not rows:
        return
    print("priority   n")
    print("---------  -")
    for r in rows:
        print("%-9s  %d" % (r["priority"], r["n"]))


COMMANDS = {"init": cmd_init, "add": cmd_add, "seen": cmd_seen, "list": cmd_list,
            "export": cmd_export, "set-status": cmd_set_status, "stats": cmd_stats}


def main(argv):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    if not argv or argv[0] not in COMMANDS:
        print(USAGE)
        sys.exit(1 if argv else 0)
    COMMANDS[argv[0]](argv[1:])


if __name__ == "__main__":
    main(sys.argv[1:])
