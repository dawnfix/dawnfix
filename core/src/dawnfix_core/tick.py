"""One deterministic tick: query sources -> fingerprint -> dedupe -> rules -> redacted documents. No LLM."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from . import findings as fnd
from . import rules as rl
from . import state as st
from .config import AwsSourceConfig, Config, GcpSourceConfig
from .sources import SourceError, Window

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_NEW = 10


@dataclass
class TickResult:
    findings: dict
    ingest: dict
    state: dict
    exit_code: int


def default_severity(event) -> str:
    return "high" if event.kind in ("alarm", "alb") else "medium"


def build_sources(config: Config):
    from .sources.aws import AwsSource
    from .sources.gcp import GcpSource

    out = []
    for s in config.sources:
        if isinstance(s, AwsSourceConfig):
            out.append(AwsSource(s, config.limits))
        elif isinstance(s, GcpSourceConfig):
            out.append(GcpSource(s, config.limits))
    return out


def _parse_iso(s):
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def source_window(state: dict, source_id: str, end: datetime, minutes: int) -> Window:
    # Start where the last successful tick of this source ended, so overlapping
    # schedules don't count the same events twice; never look back past `minutes`.
    start = end - timedelta(minutes=minutes)
    last = _parse_iso(state["windows"].get(source_id))
    if last and start < last < end:
        start = last
    return Window(start, end)


def run(config: Config, state: dict, window_minutes: int = 60, now: datetime | None = None,
        sources=None, baseline_only: bool = False, agent: bool = True) -> TickResult:
    now = (now or datetime.now(timezone.utc)).replace(second=0, microsecond=0)
    sources = build_sources(config) if sources is None else sources
    limits = config.limits

    events, source_rows = [], []
    for src in sources:
        window = source_window(state, src.id, now, window_minutes)
        row = {"id": src.id, "type": src.type, "ok": True, "error_code": None, "truncated": False}
        try:
            got = src.events(window)
            events.extend(got)
            state["windows"][src.id] = fnd.iso(now)
            row["truncated"] = bool(getattr(src, "truncated", False))
        except SourceError as e:
            row.update(ok=False, error_code=e.code)
        source_rows.append(row)

    groups: dict[str, dict] = {}
    for ev in events:
        g = groups.setdefault(ev.fingerprint, {"event": ev, "count": 0, "first": None, "last": None})
        g["count"] += ev.count
        if ev.timestamp:
            g["first"] = min(filter(None, [g["first"], ev.timestamp]))
            g["last"] = max(filter(None, [g["last"], ev.timestamp]))

    summary = {"events": sum(g["count"] for g in groups.values()), "fingerprints": len(groups),
               "new": 0, "spike": 0, "known": 0, "ignored": 0, "truncated": 0}
    out = []
    for fp, g in groups.items():
        ev, count = g["event"], g["count"]
        status, base = st.classify(state, fp, count, limits["spike_factor"], limits["spike_min_count"])
        if baseline_only:
            status = "known"
        facts = {
            "source": ev.source, "source_id": ev.source_id, "kind": ev.kind, "service": ev.service,
            "route": ev.route, "method": ev.method, "status": ev.status, "error": ev.stem,
            "error_class": ev.error_class, "alarm": ev.alarm, "count": count,
            "severity": default_severity(ev), "fingerprint": fp,
        }
        verdict = rl.apply(config.rules, facts)
        entry = st.record(state, fp, count, now, first_seen=g["first"])
        if verdict["ignore"]:
            summary["ignored"] += 1
            continue
        summary[status] += 1
        if status == "known":
            continue
        out.append(fnd.finding(
            ev, status, verdict["severity"], count, base,
            first_seen=_parse_iso(entry["first_seen"]), last_seen=g["last"] or now,
            rules=verdict["rules"], notify=verdict["notify"], phi_mode=config.phi_mode,
        ))

    out.sort(key=fnd.sort_key)
    cap = limits["max_findings"]
    summary["truncated"] = max(0, len(out) - cap)
    everything, out = out, out[:cap]

    # The agent's share (limits.issues_per_tick, limits.agent_runs_per_day): the first findings
    # in severity order, as long as today's agent runs are under the cap. Every new finding not
    # handed to the agent is forgotten again, so a later tick reports it as new.
    span = Window(now - timedelta(minutes=window_minutes), now)
    ingest = fnd.ingest_doc(fnd.findings_doc(span, config.phi_mode, source_rows, out, summary, now))
    runs = agent_runs(state, now)
    if not agent:
        # No agent this time (a public repo without upload-findings): reported and recorded,
        # nothing handed on and nothing deferred.
        handed, deferred = [], []
    else:
        handed = [] if runs >= limits["agent_runs_per_day"] else out[:limits["issues_per_tick"]]
        kept = {f["fingerprint"] for f in handed}
        deferred = [f for f in everything if f["fingerprint"] not in kept]
    for f in deferred:
        if f["status"] == "new":
            state["fingerprints"].pop(f["fingerprint"], None)
    summary["deferred"] = len(deferred)
    summary["agent_runs_today"] = runs
    summary["agent_capped"] = agent and bool(out) and not handed
    doc = fnd.findings_doc(span, config.phi_mode, source_rows, handed, summary, now)

    if source_rows and not any(r["ok"] for r in source_rows):
        code = EXIT_ERROR
    elif any(f["status"] == "new" for f in handed):
        code = EXIT_NEW
        state["agent_runs"] = {"date": now.strftime("%Y-%m-%d"), "count": runs + 1}
        summary["agent_runs_today"] = runs + 1
    else:
        code = EXIT_OK
    return TickResult(doc, ingest, state, code)


def agent_runs(state: dict, now: datetime) -> int:
    """Agent runs started today (UTC), from the state's counter."""
    r = state.get("agent_runs")
    if isinstance(r, dict) and r.get("date") == now.strftime("%Y-%m-%d") and isinstance(r.get("count"), int):
        return max(0, r["count"])
    return 0
