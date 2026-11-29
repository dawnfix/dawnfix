"""Turns raw log lines into templates: route, error class, message stem, fingerprint."""
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import unquote, urlsplit

from .redact import safe_redact

METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD")
ID_SEGMENT = re.compile(r"[0-9a-fA-F-]{8,}|\d+|[A-Za-z0-9_-]{20,}")
SAFE_SEGMENT = re.compile(r"[A-Za-z0-9_.:-]*")
# Kept as written: lowercase words (a-z, joined by - or _), version tokens (v1, v2beta), common
# static file names, and route placeholders (:id). Anything else that could be a name, a slug,
# a username or a token (digits, dots, capitals) becomes :param before it reaches findings.json
# or the hosted service (security review 29 Nov 2026, M2).
STATIC_WORD = re.compile(r"[a-z]{1,24}(?:[-_][a-z]{1,24}){0,3}")
VERSION_WORD = re.compile(r"v[0-9]{1,2}(?:alpha|beta)?[0-9]?|api[0-9]?")
STATIC_FILE = re.compile(r"[a-z][a-z_-]{0,30}\.(?:html?|php|aspx?|jsp|json|xml|txt|ico|js|css|map|png|svg|jpe?g|gif|webp|woff2?)")
# The placeholders this code writes; any other ":..." segment came in with the URL and is data.
PLACEHOLDERS = frozenset({":id", ":param", ":email", ":x", ":unmatched"})
# After a collection (a plural word: /users/, /patients/), a lowercase word is most likely a
# name or a slug (/users/jane, /patients/smith-john), unless it is one of these route words.
ROUTE_WORDS = frozenset(
    "new edit create update delete remove search find filter query list all me self mine current "
    "latest recent export import bulk batch count stats summary history settings config status "
    "health upload download login logout signin signout signup register callback verify confirm "
    "reset activate deactivate archive restore preview publish details detail info".split())
MAX_SEGMENTS = 12
ROUTE_MAX = 200
STEM_MAX = 120
CLASS_MAX = 64

ACCESS_LINE = re.compile(r"\b(" + "|".join(METHODS) + r") (/\S*|https?://\S+) (\d{3})\b")
ERROR_CLASS = re.compile(r"\b([A-Z][A-Za-z0-9]*(?:Error|Exception|Fault))\b")
ERRNO = re.compile(r"\b(E(?!RROR\b)[A-Z]{3,15})\b")
TEXT_LEVEL = re.compile(r"\b(ERROR|FATAL|CRITICAL|PANIC)\b|\[error\]|Traceback \(most recent", re.I)
TIMESTAMPS = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ][\d:.,]+(?:Z|[+-]\d{2}:?\d{2})?|\d{2}\.\d{2}\.\d{4} [\d:.]+|\d{2}/\d{2}/\d{2,4} [\d:.]+"
)
LEVEL_TAG = re.compile(r"^\W*(?:\[?(?:ERROR|FATAL|CRITICAL|WARN|INFO|DEBUG)\]?:?\s*)+", re.I)
ERROR_LEVELS = {"error", "fatal", "critical", "alert", "emergency", "panic"}


@dataclass
class Event:
    """One normalized observation from a source. `message` is raw; redact before output."""

    source: str  # aws | gcp
    source_id: str  # e.g. aws:us-east-1, gcp:my-proj
    kind: str  # log | alarm | alb
    service: str
    route: str = ""
    method: str | None = None
    status: int | None = None
    error_class: str = "Error"
    message: str = ""
    timestamp: datetime | None = None
    count: int = 1
    alarm: str = ""
    stem: str = field(default="")

    def __post_init__(self):
        if not self.stem:
            self.stem = error_stem(self.message, self.status, self.error_class)

    @property
    def fingerprint(self) -> str:
        return fingerprint(self.source, self.service, self.route, self.stem)


def _decode(s: str) -> str:
    for _ in range(10):
        d = unquote(s)
        if d == s:
            break
        s = d
    return s


def route_template(url: str) -> str:
    """'/users/123/mail/a%40b.com?x=1' -> '/users/:id/mail/:email'."""
    if not url:
        return ""
    if "://" in url:
        url = urlsplit(url).path or "/"
    u = _decode(url.split("?")[0].split("#")[0])
    u = re.sub(r"[^/]+@[^/]+", ":email", u)
    segs = []
    prev = ""
    for x in u.split("/"):
        raw = x
        if x == "" or x in PLACEHOLDERS:
            pass
        elif x.startswith(":"):
            x = ":param"
        elif ID_SEGMENT.fullmatch(x):
            x = ":id"
        elif not SAFE_SEGMENT.fullmatch(x):
            x = ":x"
        elif _is_collection(prev) and x not in ROUTE_WORDS:
            # After a collection, any shape is one item: /patients/john.smith, /users/v2.
            x = ":param"
        elif VERSION_WORD.fullmatch(x) or STATIC_FILE.fullmatch(x):
            pass
        elif not STATIC_WORD.fullmatch(x):
            x = ":param"
        segs.append(x)
        prev = raw
    if len(segs) > MAX_SEGMENTS + 1:
        segs = segs[: MAX_SEGMENTS + 1] + ["..."]
    out = "/".join(segs)
    if not out.startswith("/"):
        out = "/" + out
    return out[:ROUTE_MAX]


def _is_collection(seg: str) -> bool:
    """A plural lowercase word (users, patients, orders): what follows it is usually one item."""
    return (len(seg) > 3 and seg.endswith("s") and not seg.endswith("ss")
            and STATIC_WORD.fullmatch(seg) is not None and seg not in ROUTE_WORDS)


def clean_class(name: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_]", "", str(name))[:CLASS_MAX]
    return name if name and name[0].isalpha() else "Error"


def find_error_class(text: str, status: int | None = None) -> str:
    for rx in (ERROR_CLASS, ERRNO):
        m = rx.search(text or "")
        if m:
            return clean_class(m.group(1))
    if status and status >= 500:
        return f"HTTP{status}"
    return "Error"


def error_stem(message: str, status: int | None = None, error_class: str = "Error") -> str:
    """Stable, redacted first-line template of an error message."""
    first = (message or "").strip().splitlines()[0] if (message or "").strip() else ""
    s = TIMESTAMPS.sub("", first)
    s = LEVEL_TAG.sub("", s)
    s = safe_redact(s)
    s = re.sub(r"\b0x[0-9a-fA-F]+\b", ":hex", s)
    s = re.sub(r"(?<![:\w])\d+(?:\.\d+)?", ":n", s)
    s = re.sub(r"\s+", " ", s).strip()[:STEM_MAX]
    if not s:
        s = f"HTTP {status}" if status else error_class
    return s


def fingerprint(source: str, service: str, route: str, stem: str) -> str:
    key = "\x1f".join((source, service, route, stem))
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def _get(d, *path):
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def parse_json_record(d: dict) -> dict:
    """Pulls route/status/error out of common structured log shapes (pino, bunyan, winston, audit)."""
    method = _get(d, "req", "method") or d.get("method") or _get(d, "httpRequest", "requestMethod")
    url = (
        _get(d, "req", "url")
        or d.get("route")
        or d.get("path")
        or d.get("url")
        or _get(d, "httpRequest", "requestUrl")
    )
    status = _int(
        _get(d, "res", "statusCode")
        or d.get("status")
        or d.get("statusCode")
        or _get(d, "httpRequest", "status")
    )
    err = d.get("err") if isinstance(d.get("err"), dict) else d.get("error")
    err_class = None
    err_msg = None
    if isinstance(err, dict):
        err_class = err.get("type") or err.get("name") or err.get("code")
        err_msg = err.get("message")
    elif isinstance(err, str):
        err_msg = err
    message = err_msg or d.get("msg") or d.get("message") or ""
    if not isinstance(message, str):
        message = json.dumps(message)[:500]
    level = d.get("level") if d.get("level") is not None else d.get("severity")
    lvl_num = _int(level)
    is_error = (
        (status is not None and status >= 500)
        or (lvl_num is not None and lvl_num >= 50)
        or (isinstance(level, str) and level.lower() in ERROR_LEVELS)
        or err_class is not None
    )
    error_class = clean_class(err_class) if err_class else find_error_class(message, status)
    return {
        "method": method.upper() if isinstance(method, str) and method.upper() in METHODS else None,
        "route": route_template(url) if isinstance(url, str) else "",
        "status": status,
        "error_class": error_class,
        "message": message,
        "is_error": bool(is_error),
    }


def parse_log_message(text: str) -> dict:
    """Parses one log line (JSON or plain text)."""
    text = text or ""
    s = text.strip()
    if s.startswith("{"):
        try:
            d = json.loads(s)
            if isinstance(d, dict):
                return parse_json_record(d)
        except ValueError:
            pass
    method, route, status = None, "", None
    m = ACCESS_LINE.search(s)
    if m:
        method, route, status = m.group(1), route_template(m.group(2)), int(m.group(3))
        message = s[m.end():].strip() if status >= 500 else s
        # An access line carries no error message: keep only what follows the status
        # when it looks like one, so latency/size numbers don't split fingerprints.
        if not (ERROR_CLASS.search(message) or ERRNO.search(message)):
            message = ""
    else:
        message = s
    error_class = find_error_class(s, status)
    is_error = (status is not None and status >= 500) or bool(TEXT_LEVEL.search(s)) or bool(ERROR_CLASS.search(s))
    return {
        "method": method,
        "route": route,
        "status": status,
        "error_class": error_class,
        "message": message,
        "is_error": is_error,
    }


# One logical log entry printed over several lines (a pretty-printed error object, a stack
# trace, "caused by:" chains) arrives from CloudWatch as one event per line when the log driver
# has no multiline pattern (ECS awslogs, Docker). Lines that cannot start a record are joined to
# the record before them in the same stream, when they follow it within ENTRY_GAP_MS.
ENTRY_GAP_MS = 1000
ENTRY_MAX_LINES = 200
SAMPLE_LINES = 12
# A line that only continues a record: indented (stack frames, pretty-printed JSON), a JSON
# fragment ("key": value, a closing bracket, a lone opening one), a stack frame or a cause.
CONTINUATION = re.compile(r'^(?:\s|[}\])]|[{\[]\s*$|"[^"\n]*"\s*:|(?-i:at\s)|caused by\b|\.\.\.\s*\d+\s+more\b)', re.I)
# "SomeError: message" or "SomeException" alone on a line: the thrown error under a header line.
EXCEPTION_LINE = re.compile(r"^(?:[A-Za-z_$][\w$]*\.)*[A-Z][\w$]*(?:Error|Exception|Fault)(?::\s|\s*$)")


def starts_record(text: str) -> bool:
    """Whether a log line can begin a new log entry, or only continue the one before it."""
    text = text or ""
    s = text.strip()
    if s.startswith("{") and s.endswith("}"):
        try:
            if isinstance(json.loads(s), dict):
                return True  # one structured record on one line
        except ValueError:
            pass
    return not (CONTINUATION.match(text) or EXCEPTION_LINE.match(s))


def group_entries(lines, gap_ms: int = ENTRY_GAP_MS, max_lines: int = ENTRY_MAX_LINES):
    """Groups (stream, timestamp_ms, text) lines, in the order read, into log entries: a line
    that cannot start a record joins the last entry of its stream when it follows that entry's
    previous line within gap_ms. Yields lists of (stream, timestamp_ms, text); an entry is
    yielded once it can no longer grow, so callers can stop reading at any point."""
    open_by_stream: dict = {}
    order: list = []  # open entries, oldest first
    for stream, ts, text in lines:
        entry = open_by_stream.get(stream)
        if (entry is not None and not starts_record(text) and len(entry) < max_lines
                and ts is not None and entry[-1][1] is not None and 0 <= ts - entry[-1][1] <= gap_ms):
            entry.append((stream, ts, text))
            continue
        if entry is not None:
            order.remove(entry)
            yield entry
        entry = [(stream, ts, text)]
        open_by_stream[stream] = entry
        order.append(entry)
    yield from order


def parse_log_entry(lines: list[str]) -> dict:
    """Parses one log entry of one or more lines (parse_log_message for each). One line: exactly
    parse_log_message, so single-line fingerprints do not change. Several: one result, whose
    message starts with the line that names the error ("SomeError: message" when there is one,
    else the first error line), with the first specific error class, method, route and status
    found in any line, and is_error when any line is an error."""
    if len(lines) == 1:
        return parse_log_message(lines[0])
    parsed = [parse_log_message(x) for x in lines]
    errors = [i for i, p in enumerate(parsed) if p["is_error"]]
    if not errors:
        return {**parsed[0], "message": "\n".join(x.strip() for x in lines[:SAMPLE_LINES])}
    head = next((i for i, x in enumerate(lines) if EXCEPTION_LINE.match(x.strip())), errors[0])
    out = dict(parsed[head])
    order = [head] + [i for i in range(len(parsed)) if i != head]
    for key in ("method", "route", "status"):
        if not out[key]:
            out[key] = next((parsed[i][key] for i in order if parsed[i][key]), out[key])
    if out["error_class"] == "Error" or out["error_class"].startswith("HTTP"):
        specific = next((parsed[i]["error_class"] for i in order if parsed[i]["error_class"] != "Error"
                         and not parsed[i]["error_class"].startswith("HTTP")), None)
        if specific:
            out["error_class"] = specific
    first = parsed[head]["message"] or lines[head].strip()
    rest = [x.strip() for i, x in enumerate(lines) if i != head and x.strip()]
    out["message"] = "\n".join([first, *rest][:SAMPLE_LINES])
    out["is_error"] = True
    return out


def service_name(name: str) -> str:
    """Log group / resource name as a stable service label."""
    s = safe_redact(name or "unknown")
    s = re.sub(r"[^A-Za-z0-9_./:-]+", "_", s).strip("/_")
    return s[:128] or "unknown"
