"""Local Apple Bridges adapter. No shell, vendor API, or send/delete operation."""
import json
import os
import subprocess
from pathlib import Path
from .common import TriageError, require
from .config import folder_role

READ_COMMANDS = {"accounts", "mailboxes", "search", "thread", "read", "draft-read"}
DRAFT_COMMANDS = {"draft-create", "draft-update", "draft-open"}


class MailBridge:
    def __init__(self, binary=None, timeout=130):
        self.binary = str(Path(binary or os.environ.get("MAIL_BRIDGE_BIN") or "~/.claude/mail-bridge").expanduser())
        self.timeout = timeout

    def call(self, command, arguments=(), draft=False):
        allowed = DRAFT_COMMANDS if draft else READ_COMMANDS
        require(command in allowed and "--force" not in arguments, "Mail operation is not allowed by this adapter.", "FORBIDDEN_MAIL_WRITE")
        require(all(isinstance(a, str) for a in arguments), "Bridge arguments must be strings.")
        try:
            result = subprocess.run([self.binary, command, *arguments, "--json"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=self.timeout)
        except subprocess.TimeoutExpired:
            raise TriageError("BRIDGE_TIMEOUT", "Mail operation timed out; its coverage is incomplete.")
        except OSError as exc:
            raise TriageError("BRIDGE_UNAVAILABLE", str(exc))
        try:
            value = json.loads(result.stdout)
        except (ValueError, TypeError):
            raise TriageError("INVALID_BRIDGE_RESULT", "Bridge did not return valid JSON. Upgrade Apple Bridges and reconnect.")
        if result.returncode or not isinstance(value, dict) or value.get("ok") is not True:
            error = value.get("error", {}) if isinstance(value, dict) else {}
            raise TriageError(error.get("code", "BRIDGE_ERROR"), error.get("message", "Mail operation failed."))
        return value

    def resolve_accounts(self, config):
        actual = self.call("accounts").get("accounts", [])
        folders = self.call("mailboxes").get("mailboxes", [])
        resolved = []
        for selected in config["accounts"]:
            matches = [a for a in actual if (a.get("id") == selected["id"] if selected.get("id") else a.get("name") == selected["name"])]
            require(len(matches) == 1, "Configured account is missing or ambiguous: %s" % selected["name"], "ACCOUNT_NOT_FOUND")
            account = dict(selected); account.update({"id": matches[0]["id"], "name": matches[0]["name"]})
            account["email_addresses"] = sorted(set(selected.get("email_addresses", []) + matches[0].get("email_addresses", [])))
            require(bool(account["email_addresses"]), "No owner addresses for account %s; configure email_addresses." % account["name"], "ACCOUNT_ADDRESSES_REQUIRED")
            paths = [f["path"] for f in folders if f.get("account_id") == account["id"]]
            overrides = selected.get("folder_roles", {})
            account["roles"] = {p: folder_role(p, overrides) for p in paths}
            eligible = [p for p in paths if account["roles"][p] not in ("drafts", "trash", "junk")]
            for field in ("mailboxes", "context_mailboxes"):
                values = selected.get(field) or eligible
                require(set(values).issubset(paths), "Unknown folder path in account %s." % account["name"], "MAILBOX_NOT_FOUND")
                require(bool(values) and len(values) <= 100, "Select 1...100 exact mailbox paths per account.")
                account[field] = sorted(set(values))
            require(set(account["mailboxes"]).issubset(account["context_mailboxes"]), "context_mailboxes must include the discovery mailboxes.")
            resolved.append(account)
        return resolved

    def search(self, account, since, offset, config):
        args = ["--account", account["name"], "--since", since, "--offset", str(offset), "--max", str(config["page_size"]), "--scan-limit", str(config["scan_limit"])]
        for path in account["mailboxes"]:
            args += ["--mailbox", path]
        return self.call("search", args)

    def thread(self, seed_id, account, offset, config):
        args = ["--id", seed_id, "--account", account["name"], "--offset", str(offset), "--max", str(min(config["page_size"], 100)), "--body-limit", str(config["body_limit"]), "--scan-limit", str(config["scan_limit"])]
        for path in account["context_mailboxes"]:
            args += ["--mailbox", path]
        return self.call("thread", args)
