"""Known fingerprints between ticks, in a JSON file (kept by the workflow, e.g. actions/cache)."""
import hashlib
import hmac
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

VERSION = 1


class StateError(Exception):
    pass


def empty() -> dict:
    return {"version": VERSION, "windows": {}, "fingerprints": {}}


def load(path: str | Path) -> dict:
    p = Path(path)
    if not p.exists():
        return empty()
    try:
        data = json.loads(p.read_text() or "{}")
    except ValueError:
        raise StateError(f"{p}: not valid JSON; delete it to start fresh") from None
    if not data:
        return empty()
    if data.get("version") != VERSION or not isinstance(data.get("fingerprints"), dict):
        raise StateError(f"{p}: unknown state format; delete it to start fresh")
    data.setdefault("windows", {})
    return data


def save(path: str | Path, state: dict) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".state-", suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(state, f, indent=1, sort_keys=True)
    os.replace(tmp, p)


def baseline(entry: dict) -> float:
    """Mean count per tick in which the fingerprint was seen."""
    return entry["total"] / max(entry["ticks"], 1)


def classify(state: dict, fp: str, count: int, factor: float, min_count: int) -> tuple[str, float | None]:
    """'new' if never seen, 'spike' if count >= factor x baseline (and >= min_count), else 'known'."""
    entry = state["fingerprints"].get(fp)
    if entry is None:
        return "new", None
    base = baseline(entry)
    if count >= min_count and count >= factor * base:
        return "spike", round(base, 2)
    return "known", round(base, 2)


def record(state: dict, fp: str, count: int, now: datetime, first_seen: datetime | None = None) -> dict:
    ts = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    entry = state["fingerprints"].get(fp)
    if entry is None:
        first = (first_seen or now).strftime("%Y-%m-%dT%H:%M:%SZ")
        entry = state["fingerprints"][fp] = {"first_seen": first, "last_seen": ts, "total": 0, "ticks": 0}
    entry["last_seen"] = ts
    entry["total"] += count
    entry["ticks"] += 1
    return entry


def load_budget(path: str | Path) -> dict | None:
    """The agent-run counter file ({"date": "YYYY-MM-DD", "count": n}), or None."""
    p = Path(path)
    try:
        doc = json.loads(p.read_text()) if p.is_file() and not p.is_symlink() else None
    except (OSError, ValueError):
        return None
    if isinstance(doc, dict) and isinstance(doc.get("date"), str) and isinstance(doc.get("count"), int):
        return {"date": doc["date"], "count": doc["count"]}
    return None


def merge_budget(state: dict, budget: dict | None) -> None:
    """The higher count of the same day wins; a newer day replaces an older one."""
    if not budget:
        return
    cur = state.get("agent_runs")
    if not isinstance(cur, dict) or not isinstance(cur.get("date"), str) or budget["date"] > cur["date"]:
        state["agent_runs"] = dict(budget)
    elif budget["date"] == cur["date"]:
        state["agent_runs"] = {"date": cur["date"], "count": max(int(cur.get("count") or 0), budget["count"])}


def save_budget(path: str | Path, state: dict) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state.get("agent_runs") or {"date": "", "count": 0}) + "\n")


# --- signed state (security review L10): any workflow on the default branch can write a cache
# entry under the same name, and a forged state marks every error as known. With a key (the
# DAWNFIX_STATE_KEY secret), each file has <file>.sig, an HMAC-SHA256 of its bytes, and a file
# without a valid one is refused.

def _mac(data: bytes, key: str) -> str:
    return hmac.new(key.encode(), b"dawnfix-state:v1:" + data, hashlib.sha256).hexdigest()


def sign(path: str | Path, key: str) -> None:
    p = Path(path)
    Path(str(p) + ".sig").write_text(_mac(p.read_bytes(), key) + "\n")


def verify(path: str | Path, key: str) -> None:
    """Nothing there is fine (a first run); a file without a valid signature is refused."""
    p, sig = Path(path), Path(str(path) + ".sig")
    if not p.exists():
        return
    good = sig.is_file() and not sig.is_symlink() and not p.is_symlink() and hmac.compare_digest(
        sig.read_text().strip(), _mac(p.read_bytes(), key))
    if not good:
        raise StateError(f"{p.name}: not signed with this repo's DAWNFIX_STATE_KEY, so another workflow may have "
                         "written it; refused. If you just set the key, delete the old caches once "
                         "(gh cache delete --all, or those named dawnfix-state-v1-* and dawnfix-budget-v1-*)")
