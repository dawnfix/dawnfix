"""Redacts PII/PHI and secrets from text before it leaves the process.

Log text is written by outside users and may carry emails, phone numbers,
ids, tokens or injected instructions. Only printable ASCII leaves, with
sensitive values folded. Instruction-like text is not removed: it stays
inert data and the consumer must treat it as such.

Also usable as a stdin -> stdout filter: python -m dawnfix_core.redact
"""
import html
import re
import sys
from urllib.parse import unquote


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, c in enumerate(reversed(digits)):
        d = int(c)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _card(m: re.Match) -> str:
    digits = re.sub(r"\D", "", m.group(0))
    return ":card" if 13 <= len(digits) <= 19 and _luhn_ok(digits) else m.group(0)


def _iban(m: re.Match) -> str:
    s = re.sub(r"\s", "", m.group(0)).upper()
    if not 15 <= len(s) <= 34:
        return m.group(0)
    n = "".join(str(int(c, 36)) for c in s[4:] + s[:4])
    return ":iban" if int(n) % 97 == 1 else m.group(0)


def _intl_phone(m: re.Match) -> str:
    return ":phone" if 8 <= len(re.sub(r"\D", "", m.group(0))) <= 15 else m.group(0)


# key=value, key: value and "key": "value" (JSON) pairs whose value is a secret or personal
# data: the key stays (it explains the error), the value goes. A quoted value goes whole. The
# key is one bounded token, checked in the callback (no nested quantifiers to backtrack on).
_SECRET_KEY = re.compile(r"password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|"
                         r"session|cookie|authorization|credential", re.I)
_PII_KEY = re.compile(r"(?:[A-Za-z]{1,32}_)?(?:dob|date_?of_?birth|birth_?date|birthday|first_?name|last_?name|"
                      r"full_?name|name|surname|ssn|phone|address)", re.I)
_KV = re.compile(r"""(?<![A-Za-z0-9_-])([A-Za-z0-9_-]{1,64})(["']?\s{0,8}[:=]\s{0,8})(?!Bearer\s|Basic\s)"""
                 r"""("[^"]{0,512}"|'[^']{0,512}'|[^\s"'&,;}\]]{1,512})""", re.I)


def _kv(m: re.Match) -> str:
    key = m.group(1)
    if _SECRET_KEY.search(key):
        return f"{key}{m.group(2)}:secret"
    if _PII_KEY.fullmatch(key):
        return f"{key}{m.group(2)}:pii"
    return m.group(0)


_B64_RUN = re.compile(r"(?<![A-Za-z0-9/+=])[A-Za-z0-9/+=]{40,}(?![A-Za-z0-9/+=])")


def _b64(m: re.Match) -> str:
    """AWS secret access keys, PEM body lines and other long base64: mixed case and a digit or +."""
    t = m.group(0)
    if re.search(r"[A-Z]", t) and re.search(r"[a-z]", t) and re.search(r"[0-9+]", t):
        return ":secret"
    return t


MAX_LINE = 4096  # longer lines are cut before any rule runs (bounded time per line)

_IPV4 = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_H = r"[0-9A-Fa-f]{1,4}"

RULES = [
    (re.compile(r"-----BEGIN [A-Z ]{1,40}-----.*?(?:-----END [A-Z ]{1,40}-----|$)"), ":pem"),
    (re.compile(r"\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+", re.I), "Bearer :token"),
    (_KV, _kv),
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"), ":token"),
    (re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{16,}"), ":token"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), ":token"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"), ":jwt"),
    (_B64_RUN, _b64),
    (re.compile(r"//[^/\s:@]+:[^/\s@]+@"), "//:userinfo@"),
    # Bounded parts (a local part is at most 64 characters): linear time on long runs.
    (re.compile(r"[A-Za-z0-9._%+-]{1,64}\s{0,3}(?:@|\[at\]|\(at\))\s{0,3}[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){0,8}"
                r"\.[A-Za-z]{2,24}"), ":email"),
    (re.compile(r"\?[^\s\"']*"), "?:query"),
    (re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"), ":uuid"),
    (re.compile(r"\b[0-9a-fA-F]{24,}\b"), ":id"),
    (re.compile(r"\b(?=[A-Za-z0-9_]*\d)(?=[A-Za-z0-9_]*[A-Za-z])[A-Za-z0-9_]{20,}\b"), ":id"),
    (re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b"), _iban),
    (re.compile(r"(?<![\d.])\d(?:[ -]?\d){12,18}(?![\d.])"), _card),
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), ":ssn"),
    (re.compile(rf"(?<![\w.])(?:{_IPV4}\.){{3}}{_IPV4}(?![\w.])"), ":ip"),
    (re.compile(rf"(?<![\w:])(?:(?:{_H}:){{7}}{_H}|(?:{_H}:){{1,6}}(?::{_H}){{1,6}}|(?:{_H}:){{1,7}}:|::(?:{_H}:){{0,5}}{_H})(?![\w:])"),
     ":ip"),
    (re.compile(r"(?<![\w+])\+[1-9]\d{0,2}(?:[ .-]?\(?\d{1,4}\)?){2,5}(?![\w-])"), _intl_phone),
    (re.compile(r"(?<![\w-])\+?(?:1[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}(?![\w-])"), ":phone"),
    (re.compile(r"\b\d{7,}\b"), ":number"),
]

PRINTABLE = re.compile(r"[^ -~]")


def redact(line: str) -> str:
    line = line[:MAX_LINE]
    # Decode %xx until stable (capped) so %40 / %2540 can't hide an email.
    for _ in range(10):
        decoded = unquote(line)
        if decoded == line:
            break
        line = decoded
    line = re.sub(r"%[0-9A-Fa-f]{2}", ":enc", line)  # still encoded after the cap
    # HTML entities (&#64;, &commat;) and \\uXXXX / \\xXX escapes: decoded too, so an encoded
    # @ or digit cannot hide an email or a number from the rules.
    line = html.unescape(line)
    line = re.sub(r"\\u([0-9A-Fa-f]{4})", lambda m: chr(int(m.group(1), 16)), line)
    line = re.sub(r"\\x([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), line)
    # Printable ASCII only, before and after the rules: a decoded newline,
    # tab or control character can't start a fake output line.
    line = PRINTABLE.sub(" ", line)
    for rx, repl in RULES:
        line = rx.sub(repl, line)
    return PRINTABLE.sub(" ", line)


def safe_redact(line: str) -> str:
    try:
        return redact(line)
    except Exception:  # one bad line must not stop the tick
        return ":unparseable-line"


def main() -> None:
    sys.stdin.reconfigure(errors="replace")
    for raw in sys.stdin:
        sys.stdout.write(safe_redact(raw.rstrip("\r\n")) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
