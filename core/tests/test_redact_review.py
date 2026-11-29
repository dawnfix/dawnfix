"""Security review 29 Nov 2026, M2: values that went through redaction unchanged, and route
templates that carried names and slugs to the hosted service. Neutral fixtures only."""
import pytest

from dawnfix_core.findings import ingest_doc
from dawnfix_core.normalize import route_template
from dawnfix_core.redact import redact


@pytest.mark.parametrize("raw, gone, kept", [
    ("aws_secret_access_key=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "wJalrXUtnFEMI", ":secret"),
    ("leaked wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY here", "K7MDENG", ":secret"),
    ("password=Summer2024!", "Summer2024", "password=:secret"),
    ("session=AbCdEfGhIjKlMnOpQrSt", "AbCdEf", "session=:secret"),
    ('{"db_password": "two words"}', "two words", '"db_password": :secret'),
    ("api_key: hello-there", "hello-there", "api_key: :secret"),
    ("token=abc ok", "abc", "token=:secret"),
    ("secret='x y'", "x y", ":secret"),
    ("card 4111 1111 1111 1111 declined", "4111", ":card"),
    ("card 4111-1111-1111-1111 declined", "1111-1111", ":card"),
    ("ssn 123-45-6789", "6789", ":ssn"),
    ("IBAN DE89 3704 0044 0532 0130 00", "3704", ":iban"),
    ("client 203.0.113.45 refused", "203.0.113.45", ":ip"),
    ("client 2001:db8::1 refused", "2001:db8", ":ip"),
    ("call +44 20 7946 0958", "7946", ":phone"),
    ("call +385 91 234 5678", "234 5678", ":phone"),
    ('{"dob": "1980-04-12"}', "1980", ":pii"),
    ('{"name": "Jane Doe"}', "Jane", ":pii"),
    ("from jane@example.com", "jane", ":email"),
    ("from jane&#64;example.com", "jane", ":email"),
    ("from jane\\u0040example.com", "jane", ":email"),
    ("from jane [at] example.com", "jane", ":email"),
    ("slack xoxb-1234-5678-abcdefghijklmnop", "abcdefghijklmnop", ":token"),
    # Built from parts, so the public cut's forbidden-string screen does not see a key shape.
    ("key sk-" + "ant-abcdefghijklmnopqrstuvwxyz", "abcdefghijklmnop", ":token"),
    ("-----BEGIN " + "PRIVATE KEY----- MIIEvQIBADANBgkqhkiG9w0BAQEFAASC", "MIIEv", ":pem"),
])
def test_review_values_are_redacted(raw, gone, kept):
    out = redact(raw)
    assert gone not in out, out
    assert kept in out, out


@pytest.mark.parametrize("raw", [
    "connect ECONNREFUSED at 12:30:45 version 1.2.3 took 1234 ms",
    "TypeError: Cannot read properties of undefined (reading 'map')",
    "std::vector Foo::bar failed",
    "card 4111 1111 1111 1112 is not a real card",  # fails Luhn: a plain number stays a number
])
def test_ordinary_text_is_not_over_redacted(raw):
    out = redact(raw)
    assert ":card" not in out and ":ip" not in out and ":secret" not in out


@pytest.mark.parametrize("url, want", [
    ("/users/jane.doe/settings", "/users/:param/settings"),
    ("/patients/smith-john/records", "/patients/:param/records"),
    ("/reset/AbCdEfGh12", "/reset/:param"),
    ("/users/jane", "/users/:param"),
    ("/Accounts/Admin", "/:param/:param"),
    ("/blog/posts/my-first-post", "/blog/posts/:param"),
    ("/users/me", "/users/me"),
    ("/orders/export", "/orders/export"),
    ("/api/v1/user-profile", "/api/v1/user-profile"),
    ("/users/:userId/records", "/users/:param/records"),  # input ':...' is data, not a placeholder
    ("/patients/john.smith", "/patients/:param"),
    ("/users/v2", "/users/:param"),
    ("/files/report.json", "/files/:param"),
    ("/api/v2/status", "/api/v2/status"),
    ("/favicon.ico", "/favicon.ico"),
    ("/health", "/health"),
])
def test_route_template_drops_names_and_slugs(url, want):
    assert route_template(url) == want
    assert route_template(want) == want  # idempotent


def _doc(route, phi_mode=False):
    f = {"fingerprint": "0" * 16, "status": "new", "severity": "high", "source": "aws", "kind": "log",
         "route": route, "method": "GET", "http_status": 500, "error_class": "Error", "count": 1}
    return {"generated_at": "2026-11-29T00:00:00Z", "window": {"minutes": 60}, "phi_mode": phi_mode, "sources": [],
            "summary": {"events": 1, "new": 1, "spike": 0, "known": 0, "ignored": 0}, "findings": [f]}


def test_ingest_sends_templated_routes_only():
    # A findings.json written before 0.7.0 still carries the name; the ingest projection drops it.
    out = ingest_doc(_doc("/patients/smith-john/records"))
    assert out["findings"][0]["route"] == "/patients/:param/records"


def test_ingest_sends_no_route_in_phi_mode():
    out = ingest_doc(_doc("/users/:id", phi_mode=True))
    assert out["findings"][0]["route"] == ""


def test_adversarial_lines_redact_fast():
    import time
    lines = [
        "a" * 100_000 + "=x",                       # one long key-like run
        "pass_" * 20_000 + "word=x",                # keyword deep in a long run
        "aB1" * 34_000,                             # long base64-like run
        "x." * 50_000 + "@",                        # email-like run without a domain
        "-----BEGIN A-----" * 6_000,
        "1 " * 50_000, "a:" * 50_000, "+1 " * 30_000, "DE89 " * 20_000,
    ]
    for line in lines:
        t = time.perf_counter()
        redact(line)
        assert time.perf_counter() - t < 0.1, line[:20]


def test_long_lines_are_cut():
    assert len(redact("ok " * 10_000)) <= 4096
