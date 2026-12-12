"""Shared, provider-neutral validation and time handling (Python 3.9+)."""
import hashlib
import json
import re
from datetime import datetime, timezone
from email.utils import parseaddr
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

PRIORITIES = ("urgent", "important", "normal", "low")
STATUSES = ("todo", "waiting", "done")
ORIGINS = ("user", "rule", "model", "system")


class TriageError(Exception):
    def __init__(self, code, message, details=None):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details

    def as_dict(self):
        value = {"code": self.code, "message": self.message}
        if self.details is not None:
            value["details"] = self.details
        return value


def require(condition, message, code="INVALID_ARGUMENT"):
    if not condition:
        raise TriageError(code, message)


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(dumps(value).encode("utf-8")).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def zone(name):
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, TypeError, ValueError):
        raise TriageError("INVALID_TIME_ZONE", "Use an installed IANA time zone, e.g. Europe/Berlin.")


def parse_time(value, time_zone="UTC", allow_date=True):
    require(isinstance(value, str) and len(value) <= 100, "Timestamp must be ISO8601 text.")
    raw = value.strip()
    try:
        if len(raw) == 10:
            require(allow_date, "An exact timestamp is required.")
            dt = datetime.strptime(raw, "%Y-%m-%d")
        else:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            z = zone(time_zone)
            localized = dt.replace(tzinfo=z)
            back = localized.astimezone(timezone.utc).astimezone(z).replace(tzinfo=None)
            require(back == dt, "Nonexistent local time; supply an explicit UTC offset.")
            require(dt.replace(tzinfo=z, fold=0).utcoffset() == dt.replace(tzinfo=z, fold=1).utcoffset(),
                    "Ambiguous local time; supply an explicit UTC offset.")
            dt = localized
        return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise TriageError("INVALID_TIMESTAMP", "Invalid timestamp: %s" % value)


def utc(value, time_zone="UTC"):
    return parse_time(value, time_zone).isoformat(timespec="microseconds").replace("+00:00", "Z")


def text(value, field, required=False, limit=50000):
    require(isinstance(value, str) and "\0" not in value and len(value) <= limit,
            "%s must be text of at most %d characters without NUL." % (field, limit))
    if required:
        require(bool(value.strip()), "%s must not be empty." % field)
    return value


def integer(value, field, minimum=0, maximum=1000000):
    require(type(value) is int and minimum <= value <= maximum,
            "%s must be an integer in %d...%d." % (field, minimum, maximum))
    return value


def boolean(value, field):
    require(type(value) is bool, "%s must be a boolean." % field)
    return value


def choice(value, values, field):
    require(value in values, "Invalid %s: choose %s." % (field, ", ".join(values)))
    return value


def keys(value, allowed, required=()):
    require(isinstance(value, dict), "Expected a JSON object.")
    require(not set(value).difference(allowed), "Unknown fields: %s" % ", ".join(sorted(set(value).difference(allowed))))
    require(not set(required).difference(value), "Missing fields: %s" % ", ".join(sorted(set(required).difference(value))))


def string_list(value, field, limit=500):
    require(isinstance(value, list) and len(value) <= limit, "%s must be an array of up to %d strings." % (field, limit))
    return [text(v, field, required=True, limit=4000) for v in value]


def email(value):
    return parseaddr(value or "")[1].strip().casefold()


def mid(value):
    return (value or "").strip().strip("<>").strip()


def json_load(value, fallback):
    return json.loads(value) if value else fallback


def short_error(exc):
    return exc.as_dict() if isinstance(exc, TriageError) else {"code": "IO_ERROR", "message": str(exc)[:1000]}
