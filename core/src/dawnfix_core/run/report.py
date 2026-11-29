"""dawnfix run report: the optional Enterprise calls to the hosted service, the same as the
reusable workflow's: POST /v1/ingest (the read stage's ingest.json) and POST /v1/prs (each PR
the publish stage opened, or a PR's merged/closed state). Only DAWNFIX_ENTERPRISE_KEY; without
it, the standard Enterprise line and nothing sent. Never fails the pipeline.

--parity / --flare: the same POSTs as the Parity and Flare reusable workflows (/v1/parity,
/v1/flare), for the GitLab and Bitbucket templates of Parity and Flare: the document is checked
for its schema, printed in full, then sent; the answers are worded as the workflows word them."""
import json
import re
from pathlib import Path

from .scrub import say
from .web import Http, host_of

NEED_KEY = {
    "ingest": "Hosted reporting (status page and digest) needs an Enterprise key. Contact dawnfix@sivakoza.ai to get one.",
    "prs": "Hosted PR tracking needs an Enterprise key. Contact dawnfix@sivakoza.ai to get one.",
}
# Parity and Flare: what the workflows say, per tool.
TOOLS = {
    "parity": dict(schema="dawnfix.parity/1", path="/v1/parity",
                   need="Hosted Parity history (status page and weekly email) needs an Enterprise key. Contact dawnfix@sivakoza.ai to get one.",
                   what="counts only, no names, no values",
                   ok="run recorded for the status page and the weekly email",
                   miss="this run is missing from the weekly email and status page",
                   will_miss="the weekly email and status page will miss this run"),
    "flare": dict(schema="dawnfix.flare/1", path="/v1/flare",
                  need="Hosted Flare history (status page and new-exposure email) needs an Enterprise key. Contact dawnfix@sivakoza.ai to get one.",
                  what="counts and hashed account ids only, no names, no token",
                  ok="run recorded for the status page and the digest",
                  miss="this run is missing from the alerts and the status page",
                  will_miss="the alerts and the status page will miss this run"),
}
KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _post(http, base, path, key, repo, data: bytes, run_id="", repo_host=""):
    headers = {"Content-Type": "application/json", "X-Dawnfix-Repo": repo}
    if run_id and re.match(r"^[0-9]{1,20}$", run_id):
        headers["X-Dawnfix-Run"] = run_id
    # Where the run is, so the hosted links point at the right CI (absent: GitHub).
    if repo_host in ("github", "gitlab", "bitbucket"):
        headers["X-Dawnfix-Host"] = repo_host
    # The key goes only to the configured hosted-service host (web.Http checks).
    return http.request("POST", f"{base}{path}", headers=headers, body=data, token=key,
                        allowed_hosts=(host_of(base),))


def run_tool_report(kind: str, doc: Path, *, env, ctx, http: Http) -> int:
    """POST a Parity or Flare ingest document, as the reusable workflow does. Never fails."""
    t = TOOLS[kind]
    key = env.get("DAWNFIX_ENTERPRISE_KEY", "")
    if not key:
        say(t["need"])
        return 0
    if not KEY_RE.match(key):
        say(f"warning: {t['need']}")
        say("DAWNFIX_ENTERPRISE_KEY is not a key (it has characters a key never has); nothing sent")
        return 0
    base = (env.get("DAWNFIX_INGEST_URL") or "https://dawnfix.dev").rstrip("/")
    if not base.startswith("https://"):
        say(f"warning: the ingest URL must be an https base URL (the template appends {t['path']}); nothing sent")
        return 0
    try:
        data = json.loads(doc.read_text())
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict) or data.get("schema") != t["schema"]:
        say(f"warning: {doc} is not a {t['schema']} document; nothing sent")
        return 0
    repo = ctx.repo
    if not repo:
        say("warning: no repo detected (set DAWNFIX_REPO); nothing sent")
        return 0
    say(f"Sending exactly this ({t['what']}), and the repository name and run ID in headers "
        "(X-Dawnfix-Repo, X-Dawnfix-Run):")
    say(json.dumps(data, separators=(",", ":")))
    r = _post(http, base, t["path"], key, repo, doc.read_bytes(), ctx.run_id, ctx.repo_host)
    c = r.status
    body = r.data if isinstance(r.data, dict) else {}
    if c == 201:
        if kind == "flare" and body.get("alert") is True:
            say("warning: flare: new exposure since the last run; the workspace was emailed (names: this pipeline's report)")
        else:
            say(f"{kind}: HTTP 201, {t['ok']}")
    elif c == 200:
        say(f"{kind}: HTTP 200, this run was already recorded")
    elif c == 402:
        say(f"warning: {t['need']}")
        say(f"{kind}: HTTP 402, this key does not cover hosted reporting for this repo")
    elif c == 401:
        say(f"warning: {t['need']}")
        say(f"{kind}: HTTP 401, the key is not a known Enterprise key; check the DAWNFIX_ENTERPRISE_KEY variable")
    elif c == 403:
        say(f"warning: {t['need']}")
        say(f"{kind}: HTTP 403, the Enterprise key or its subscription was revoked")
    elif c in (400, 413, 415):
        say(f"warning: {kind} rejected the payload (HTTP {c} at {body.get('path', '?')}); {t['miss']}")
    elif c == 429:
        say(f"warning: {kind} rate limited (HTTP 429); {t['miss']}")
    else:
        say(f"warning: {kind} POST failed (HTTP {c:03d}); {t['will_miss']}")
    return 0


def run_report(*, env, ctx, http: Http, ingest: Path | None = None, opened: Path | None = None,
               pr_state: str = "", branch: str = "", pr_url: str = "") -> int:
    key = env.get("DAWNFIX_ENTERPRISE_KEY", "")
    what = "ingest" if ingest else "prs"
    if not key:
        say(NEED_KEY[what])
        return 0
    if not KEY_RE.match(key):
        say(f"warning: {NEED_KEY[what]}")
        say("DAWNFIX_ENTERPRISE_KEY is not a key (it has characters a key never has); nothing sent")
        return 0
    base = (env.get("DAWNFIX_INGEST_URL") or "https://dawnfix.dev").rstrip("/")
    if not base.startswith("https://"):
        say("warning: the ingest URL must be an https base URL (the engine appends /v1/ingest); nothing sent")
        return 0
    repo = ctx.repo
    if not repo:
        say("warning: no repo detected (set DAWNFIX_REPO); nothing sent")
        return 0
    if ingest:
        r = _post(http, base, "/v1/ingest", key, repo, ingest.read_bytes(), ctx.run_id, ctx.repo_host)
        c = r.status
        if c == 201:
            say("ingest: HTTP 201, tick recorded")
        elif c == 200:
            say("ingest: HTTP 200, this run was already recorded")
        elif c in (401, 402, 403):
            say(f"warning: {NEED_KEY['ingest']}")
            say(f"ingest: HTTP {c}, the Enterprise key was not accepted")
        elif c in (400, 413, 415):
            p = r.data.get("path", "?") if isinstance(r.data, dict) else "?"
            say(f"warning: ingest rejected the payload (HTTP {c} at {p}); this tick is missing from the digest and status page")
        elif c == 429:
            say("warning: ingest rate limited (HTTP 429); this tick is missing from the digest and status page")
        else:
            say(f"warning: ingest POST failed (HTTP {c:03d}); digest and status page will miss this tick")
    items = []
    if opened and opened.is_file():
        items = [(o["fingerprint"], o["url"], "open") for o in json.loads(opened.read_text()).get("opened", [])]
    if pr_state:
        fp = branch.removeprefix("dawnfix/")
        if not re.match(r"^[0-9a-f]{16}$", fp):
            say(f"{branch} is not a dawnfix fix branch; nothing to send")
        elif pr_state not in ("merged", "closed"):
            say("--pr-state must be merged or closed")
            return 2
        else:
            items.append((fp, pr_url, pr_state))
    for fp, url, state in items:
        data = json.dumps({"fingerprint": fp, "pr_url": url, "state": state}).encode()
        c = _post(http, base, "/v1/prs", key, repo, data).status
        if c == 200:
            say(f"service: PR state {state} recorded")
        elif c in (401, 402, 403):
            say(f"warning: {NEED_KEY['prs']}")
            say(f"service: HTTP {c}, the Enterprise key was not accepted")
        elif c == 404:
            say("warning: service does not know this repo or finding yet (HTTP 404); the ingest of this run may have failed")
        else:
            say(f"warning: PR state POST failed (HTTP {c:03d})")
    return 0
