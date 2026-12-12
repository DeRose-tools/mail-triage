"""Explicit account scope, portable JSON settings and legacy Markdown import."""
import json
import re
import unicodedata
from pathlib import Path
from .common import boolean, fingerprint, integer, keys, require, string_list, text, zone

DEFAULTS = {"version": 2, "language": "Italian", "time_zone": "Europe/Berlin", "accounts": [],
            "initial_days": 30, "overlap_hours": 48, "page_size": 50, "max_pages": 100,
            "scan_limit": 20000, "thread_limit": 100, "body_limit": 12000,
            "profile": None, "dashboard_format": "v2", "max_workers": 3}


def load_config(path, allow_empty=False):
    path = Path(path).expanduser().resolve()
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8")) if path.suffix == ".json" else import_markdown(path)
    else:
        legacy = path.with_suffix(".md")
        data = import_markdown(legacy) if legacy.exists() else {}
    config = validate_config(data, allow_empty=allow_empty)
    config["_path"] = str(path)
    profile = config.get("profile")
    if profile:
        file = Path(profile).expanduser()
        if not file.is_absolute():
            file = path.parent / file
        require(file.is_file(), "Configured profile file does not exist.")
        config["_profile_text"] = file.read_text(encoding="utf-8")
        config["_profile_hash"] = fingerprint(config["_profile_text"])
    else:
        config["_profile_text"] = ""; config["_profile_hash"] = "none"
    return config


def import_markdown(path):
    content = Path(path).read_text(encoding="utf-8")
    accounts = {}
    for line in content.splitlines():
        if not line.lstrip().startswith("|"):
            continue
        columns = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(columns) >= 3 and columns[2].casefold() in ("yes", "si", "sì", "true"):
            name = columns[0]
            require(name and not name.startswith("<"), "Fill in actual account names before running triage.")
            # This upgrade explicitly discovers incoming and outgoing updates throughout
            # the selected accounts. Context and intake both exclude known non-mail folders.
            accounts[name] = {"name": name, "mailboxes": None, "context_mailboxes": None,
                              "email_addresses": [], "folder_roles": {}}
    language = re.search(r"Preferred language:\s*([^\n]+)", content, re.I)
    timezone = re.search(r"\b(?:Europe|America|Asia|Africa|Australia|Pacific|Atlantic|Indian)/[A-Za-z_]+(?:/[A-Za-z_]+)?\b", content)
    profiles = list((Path(path).parent / "profiles").glob("*.md"))
    profiles = [p for p in profiles if p.name != "TEMPLATE.md"]
    return {"accounts": list(accounts.values()), "language": language.group(1).strip() if language else "Italian",
            "time_zone": timezone.group(0) if timezone else "Europe/Berlin", "dashboard_format": "legacy",
            "profile": str(profiles[0].relative_to(Path(path).parent)) if len(profiles) == 1 else None}


def validate_config(data, allow_empty=False):
    keys(data, set(DEFAULTS))
    value = dict(DEFAULTS); value.update(data)
    require(value["version"] == 2, "Configuration version must be 2.")
    zone(value["time_zone"]); text(value["language"], "language", required=True, limit=200)
    require(value["dashboard_format"] in ("v2", "legacy"), "dashboard_format must be v2 or legacy.")
    require(isinstance(value["accounts"], list) and (allow_empty or value["accounts"]), "Configure at least one authorized account.")
    seen = set()
    for account in value["accounts"]:
        keys(account, {"name", "id", "email_addresses", "mailboxes", "context_mailboxes", "folder_roles"}, {"name"})
        text(account["name"], "account.name", required=True, limit=1000)
        identity = account.get("id") or account["name"]
        require(identity not in seen, "Duplicate configured account."); seen.add(identity)
        if account.get("id"):
            text(account["id"], "account.id", required=True, limit=1000)
        string_list(account.get("email_addresses", []), "email_addresses", 100)
        for field in ("mailboxes", "context_mailboxes"):
            if account.get(field) is not None:
                require(bool(string_list(account[field], field, 100)), "Use null for all eligible folders, or a nonempty explicit folder array.")
        roles = account.get("folder_roles", {})
        require(isinstance(roles, dict), "folder_roles must map exact paths to roles.")
        for name, role in roles.items():
            text(name, "folder path", required=True, limit=4000)
            require(role in ("inbox", "sent", "archive", "drafts", "outbox", "trash", "junk", "other"), "Unknown folder role.")
    for field, a, b in (("max_workers", 1, 8), ("initial_days", 1, 36500), ("overlap_hours", 1, 8760), ("page_size", 1, 200), ("max_pages", 1, 10000), ("scan_limit", 1, 20000), ("thread_limit", 1, 2000), ("body_limit", 1, 60000)):
        integer(value[field], field, a, b)
    if value["profile"] is not None:
        text(value["profile"], "profile", required=True, limit=4000)
    return value


# These are conventional-role hints, not a claim that arbitrary IMAP folders have
# native Mail roles. Explicit config overrides them and is shown by doctor.
def folder_role(path, overrides):
    if path in overrides:
        return overrides[path]
    leaf = path.rsplit("/", 1)[-1].strip().casefold()
    leaf = "".join(c for c in unicodedata.normalize("NFKD", leaf) if not unicodedata.combining(c))
    names = {"inbox": {"inbox", "posta in arrivo", "posteingang"},
             "sent": {"sent", "sent messages", "sent items", "posta inviata", "inviata", "gesendet", "gesendete objekte", "envoyes"},
             "drafts": {"drafts", "bozze", "entwurfe", "brouillons"},
             "trash": {"trash", "deleted messages", "deleted items", "cestino", "papierkorb", "corbeille"},
             "junk": {"junk", "junk email", "spam", "posta indesiderata", "indesiderata"},
             "outbox": {"outbox", "posta in uscita", "postausgang"}, "archive": {"archive", "archivio", "archiv"}}
    return next((role for role, labels in names.items() if leaf in labels), "other")
