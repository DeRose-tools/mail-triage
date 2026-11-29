#!/usr/bin/env bash
# mail-triage: local archive of classified emails. Needs only bash and sqlite3 (both ship with macOS).
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DB="${MAIL_TRIAGE_DB:-$DIR/data/mail.db}"

esc() { printf '%s' "${1//\'/\'\'}"; }

init() {
  mkdir -p "$(dirname "$DB")"
  sqlite3 "$DB" "CREATE TABLE IF NOT EXISTS mails(
    mid TEXT PRIMARY KEY, account TEXT, received TEXT, from_name TEXT, subject TEXT,
    category TEXT,
    priority TEXT CHECK(priority IN ('urgent','important','normal','low')),
    summary TEXT, action TEXT,
    status TEXT NOT NULL DEFAULT 'todo' CHECK(status IN ('todo','waiting','done')),
    thread TEXT, updated TEXT DEFAULT (datetime('now')));
    CREATE INDEX IF NOT EXISTS idx_mails_received ON mails(received);"
}

valid_status() {
  case "$1" in todo|waiting|done) printf '%s' "$1" ;; *) echo "invalid status: $1 (todo|waiting|done)" >&2; exit 1 ;; esac
}
valid_priority() {
  case "$1" in urgent|important|normal|low) printf '%s' "$1" ;; *) echo "invalid priority: $1" >&2; exit 1 ;; esac
}

# Builds the WHERE clause from --status, --priority and --since YYYY-MM-DD
build_where() {
  WHERE="1"
  while [ $# -gt 0 ]; do
    [ $# -ge 2 ] || { echo "option without a value: $1" >&2; exit 1; }
    local v
    case "$1" in
      --status)   v="$(valid_status "$2")";   WHERE="$WHERE AND status='$v'" ;;
      --priority) v="$(valid_priority "$2")"; WHERE="$WHERE AND priority='$v'" ;;
      --since)    WHERE="$WHERE AND received >= '$(esc "$2")'" ;;
      *) echo "unknown option: $1" >&2; exit 1 ;;
    esac
    shift 2
  done
}

cmd_add() {
  init
  local j; j="$(cat)"
  [ -n "$j" ] || { echo "add: no JSON on stdin" >&2; exit 1; }
  j="$(esc "$j")"
  sqlite3 "$DB" "
    INSERT INTO mails(mid,account,received,from_name,subject,category,priority,summary,action,status,thread)
    SELECT json_extract(value,'\$.mid'), json_extract(value,'\$.account'), json_extract(value,'\$.received'),
           json_extract(value,'\$.from_name'), json_extract(value,'\$.subject'), json_extract(value,'\$.category'),
           json_extract(value,'\$.priority'), json_extract(value,'\$.summary'), json_extract(value,'\$.action'),
           COALESCE(json_extract(value,'\$.status'),'todo'), json_extract(value,'\$.thread')
    FROM json_each(CASE WHEN json_type('$j')='array' THEN '$j' ELSE json_array(json('$j')) END)
    WHERE true
    ON CONFLICT(mid) DO UPDATE SET account=excluded.account, received=excluded.received,
      from_name=excluded.from_name, subject=excluded.subject, category=excluded.category,
      priority=excluded.priority, summary=excluded.summary, action=excluded.action,
      thread=excluded.thread, updated=datetime('now');
    SELECT changes() || ' rows saved';"
}

cmd_seen() {
  init
  local m
  for m in "$@"; do sqlite3 "$DB" "SELECT mid FROM mails WHERE mid='$(esc "$m")';"; done
}

cmd_list() {
  init; build_where "$@"
  sqlite3 -header -column "$DB" "SELECT priority, substr(received,1,16) AS received, from_name, subject, category, status
    FROM mails WHERE $WHERE
    ORDER BY CASE priority WHEN 'urgent' THEN 0 WHEN 'important' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END, received DESC;"
}

cmd_export() {
  init; build_where "$@"
  local out
  out="$(sqlite3 -json "$DB" "SELECT mid AS id, substr(received,1,10) AS date, substr(received,12,5) AS time,
    from_name, subject, category, priority, summary, action, status
    FROM mails WHERE $WHERE ORDER BY received DESC;")"
  if [ -n "$out" ]; then printf '%s\n' "$out"; else echo '[]'; fi
}

cmd_set_status() {
  [ $# -eq 2 ] || { echo "usage: triage.sh set-status <mid> <todo|waiting|done>" >&2; exit 1; }
  init
  local st; st="$(valid_status "$2")"
  sqlite3 "$DB" "UPDATE mails SET status='$st', updated=datetime('now') WHERE mid='$(esc "$1")'; SELECT changes() || ' rows updated';"
}

cmd_stats() {
  init
  sqlite3 -header -column "$DB" "SELECT priority, COUNT(*) AS n FROM mails
    GROUP BY priority ORDER BY CASE priority WHEN 'urgent' THEN 0 WHEN 'important' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END;"
}

usage() {
  cat <<'USAGE'
usage: triage.sh <command>
  init                          create the database
  add                           store classified emails (JSON on stdin: object or array)
  seen <mid>...                 print the IDs already stored
  list [--status S] [--priority P] [--since YYYY-MM-DD]
  export [--status S] [--priority P] [--since YYYY-MM-DD]   JSON for the dashboard
  set-status <mid> <todo|waiting|done>
  stats                         count by priority
Database: data/mail.db (or the MAIL_TRIAGE_DB variable)
USAGE
}

c="${1:-}"; [ $# -gt 0 ] && shift
case "$c" in
  init) init && echo "database ready: $DB" ;;
  add) cmd_add ;;
  seen) cmd_seen "$@" ;;
  list) cmd_list "$@" ;;
  export) cmd_export "$@" ;;
  set-status) cmd_set_status "$@" ;;
  stats) cmd_stats ;;
  *) usage; [ -z "$c" ] || exit 1 ;;
esac
