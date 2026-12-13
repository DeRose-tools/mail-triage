#!/usr/bin/env python3
"""Provider-neutral Mail triage CLI. Python 3.9+, standard library only."""
import argparse
import json
import sqlite3
import sys
from pathlib import Path
from mail_triage.api import Application
from mail_triage.common import TriageError, dumps, require, short_error
from mail_triage.config import import_markdown, validate_config


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", help="Archive path (or MAIL_TRIAGE_DB)")
    p.add_argument("--config", help="JSON config path (or MAIL_TRIAGE_CONFIG; legacy Markdown supported)")
    commands = p.add_subparsers(dest="command")
    for name in ("init", "doctor", "stats", "rules"):
        sub = commands.add_parser(name); sub.add_argument("--request")
    for name in ("list", "export"):
        sub = commands.add_parser(name)
        for field in ("status", "priority", "since", "query", "account-id"):
            sub.add_argument("--" + field)
        sub.add_argument("--needs-review", action="store_true", default=None)
        sub.add_argument("--limit", type=int); sub.add_argument("--offset", type=int)
        sub.add_argument("--legacy", action="store_true"); sub.add_argument("--json", action="store_true")
        sub.add_argument("--request")
    sub = commands.add_parser("sync"); sub.add_argument("--run-id"); sub.add_argument("--since"); sub.add_argument("--request")
    sub = commands.add_parser("run"); sub.add_argument("run_id", nargs="?"); sub.add_argument("--request")
    for name in ("runs", "publications"):
        sub = commands.add_parser(name); sub.add_argument("--limit", type=int); sub.add_argument("--request")
    sub = commands.add_parser("seen"); sub.add_argument("ids", nargs="*"); sub.add_argument("--request")
    for name in ("context", "refresh-thread"):
        sub = commands.add_parser(name); sub.add_argument("thread_id", nargs="?"); sub.add_argument("--request")
        if name == "context":
            sub.add_argument("--message-offset", type=int); sub.add_argument("--limit", type=int); sub.add_argument("--history-limit", type=int)
            for field in ("note-offset", "note-limit", "action-offset", "action-limit"): sub.add_argument("--" + field, type=int)
        else:
            sub.add_argument("--run-id")
    sub = commands.add_parser("set-status"); sub.add_argument("thread_id"); sub.add_argument("status")
    sub = commands.add_parser("set-state"); sub.add_argument("thread_id", nargs="?")
    for field in ("status", "priority", "category"):
        sub.add_argument("--" + field)
    sub.add_argument("--request")
    for name in ("add", "ingest", "save-rule"):
        sub = commands.add_parser(name); sub.add_argument("--request")
    for name in ("save-analysis", "set-action"):
        sub = commands.add_parser(name); sub.add_argument("thread_id", nargs="?"); sub.add_argument("--request")
    sub = commands.add_parser("add-note"); sub.add_argument("thread_id", nargs="?"); sub.add_argument("--body"); sub.add_argument("--origin", choices=("user", "model")); sub.add_argument("--provider"); sub.add_argument("--model"); sub.add_argument("--client-key"); sub.add_argument("--request")
    sub = commands.add_parser("report"); sub.add_argument("--open-browser", action="store_true", default=None); sub.add_argument("--request")
    sub = commands.add_parser("snapshot"); sub.add_argument("--publication-id"); sub.add_argument("--legacy", action="store_true", default=None); sub.add_argument("--allow-partial", action="store_true", default=None); sub.add_argument("--request")
    sub = commands.add_parser("publication"); sub.add_argument("publication_id", nargs="?"); sub.add_argument("--content-hash"); sub.add_argument("--state", choices=("published", "failed")); sub.add_argument("--reference"); sub.add_argument("--error"); sub.add_argument("--request")
    sub = commands.add_parser("reply-draft"); sub.add_argument("thread_id", nargs="?"); sub.add_argument("--body"); sub.add_argument("--expected-revision", type=int); sub.add_argument("--reply-all", action="store_true", default=None); sub.add_argument("--client-key"); sub.add_argument("--request")
    for name in ('work-prepare','work-status','work-claim','work-context','work-heartbeat','work-complete','work-fail','work-retry','open-draft'):
        sub = commands.add_parser(name); sub.add_argument('--request', required=True)
    sub = commands.add_parser("config-import"); sub.add_argument("source"); sub.add_argument("output")
    return p


def read_json():
    raw = sys.stdin.read(2000001)
    require(raw.strip() and len(raw) <= 2000000, "Provide JSON on stdin (maximum 2 MB).")
    return json.loads(raw)


def main(argv=None):
    p = parser(); namespace = p.parse_args(argv)
    if not namespace.command:
        p.print_help(); return 0
    values = vars(namespace); command = values.pop("command")
    db_path, config_path = values.pop("db"), values.pop("config")
    raw_request = values.pop("request", None)
    app = None
    try:
        if command == "config-import":
            data = validate_config(import_markdown(values["source"]))
            path = Path(values["output"]).expanduser()
            with path.open("x", encoding="utf-8") as file:
                file.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            path.chmod(0o600)
            print(dumps({"ok": True, "path": str(path)})); return 0
        args = json.loads(raw_request) if raw_request is not None else {k: v for k, v in values.items() if v is not None and k != "json"}
        if raw_request is None:
            if command == "add": args = {"rows": read_json()}
            if command in ("ingest", "save-rule"):
                value = read_json(); args = {"rule": value} if command == "save-rule" else value
            if command == "save-analysis": args["analysis"] = read_json()
            if command == "set-action": args["action"] = read_json()
            if command == "add-note" and "body" not in args: args["body"] = sys.stdin.read(50001)
            if command == "reply-draft" and "body" not in args: args["body"] = sys.stdin.read(100001)
            if command == "set-status": command = "set-state"
        app = Application(db_path=db_path, config_path=config_path)
        result = app.call(command, args)
        if command == "seen" and raw_request is None:
            for row in result["seen"]: print(row["id"])
        elif command == "list" and not namespace.__dict__.get("json") and raw_request is None:
            for row in result["threads"]:
                print("%s  %s  %s  %s  %s" % (row["id"], row["priority"], row["status"], row["last_activity"], row["subject"]))
        else:
            print(dumps(result))
        return 0
    except (TriageError, ValueError, OSError, TypeError, sqlite3.Error) as exc:
        print(dumps({"ok": False, "error": short_error(exc)})); return 1
    finally:
        if app: app.close()


if __name__ == "__main__":
    sys.exit(main())
