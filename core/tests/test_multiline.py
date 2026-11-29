"""One log entry printed over several lines (a pretty-printed error object, a stack trace, a
"caused by" chain) comes back from CloudWatch as one event per line when the log driver has no
multiline pattern. Those lines are one entry and one fingerprint, not one per line."""
import json
from datetime import timedelta

import boto3
from botocore.stub import ANY, Stubber

from dawnfix_core.config import AwsSourceConfig, LogGroup
from dawnfix_core.normalize import Event, group_entries, parse_log_entry, parse_log_message, starts_record
from dawnfix_core.sources import Window
from dawnfix_core.sources.aws import AwsSource, make_client
from tests.conftest import NOW

T = 1761559200000
# The lines of one entry that a filter for Error/Exception returns: the header, the thrown error,
# its cause and the matching lines of the error object printed after it. Neutral text.
ENTRY = [
    "[App] 1  - 11/29/2026, 1:03:37 PM   ERROR [RequestHandler] Forbidden",
    "AccessDeniedException: Forbidden",
    "    at Guard.check (/app/dist/guard.js:10:15)",
    "caused by: AccessDeniedException: Forbidden",
    '    "error": "Forbidden",',
    '  "status": "error",',
    '  "name": "AccessDeniedException"',
    '  "type": "AccessDeniedException",',
    "}",
]


def lines(texts, stream="app/web/1", t=T, step=0):
    return [(stream, t + i * step, x) for i, x in enumerate(texts)]


def test_the_entry_shape_seen_is_one_entry():
    entries = list(group_entries(lines(ENTRY)))
    assert len(entries) == 1 and len(entries[0]) == len(ENTRY)
    p = parse_log_entry([x for _, _, x in entries[0]])
    assert p["is_error"] and p["error_class"] == "AccessDeniedException"
    ev = Event(source="aws", source_id="aws:us-east-1", kind="log", service="web", message=p["message"],
               error_class=p["error_class"])
    assert ev.stem == "AccessDeniedException: Forbidden"
    assert "name" in p["message"] and "caused by" in p["message"]


def test_without_the_header_still_one_fingerprint_and_the_same_as_the_thrown_line_alone():
    """Whatever subset of the entry's lines matched, its fingerprint is the thrown error's."""
    def fp(texts):
        [entry] = list(group_entries(lines(texts)))
        p = parse_log_entry([x for _, _, x in entry])
        return Event(source="aws", source_id="s", kind="log", service="web", route=p["route"],
                     message=p["message"], error_class=p["error_class"]).fingerprint
    alone = fp(["AccessDeniedException: Forbidden"])
    assert fp(ENTRY) == alone
    assert fp(ENTRY[1:]) == alone
    assert fp([ENTRY[1], ENTRY[6], ENTRY[7]]) == alone


def test_single_line_entries_keep_their_fingerprint():
    for text in ["TypeError: Cannot read properties of null (reading 'id')",
                 json.dumps({"level": 50, "msg": "boom", "err": {"type": "TypeError", "message": "x"}}),
                 "2026-11-29T13:03:37Z ERROR worker failed: timeout after 30 s",
                 '  "name": "AccessDeniedException"']:
        assert parse_log_entry([text]) == parse_log_message(text)


def test_streams_gaps_and_record_starts_split_entries():
    # Interleaved streams never join.
    mixed = [("a", T, ENTRY[1]), ("b", T, "OtherError: boom"), ("a", T, ENTRY[6]), ("b", T, '  "name": "OtherError"')]
    got = [[x for _, _, x in e] for e in group_entries(mixed)]
    assert sorted(got) == sorted([[ENTRY[1], ENTRY[6]], ["OtherError: boom", '  "name": "OtherError"']])
    # More than a second apart: separate entries.
    assert len(list(group_entries(lines([ENTRY[1], ENTRY[6]], step=1500)))) == 2
    # One-line JSON records and timestamped lines start their own entry, even in the same millisecond.
    recs = [json.dumps({"level": 50, "msg": f"e{i}"}) for i in range(3)]
    assert len(list(group_entries(lines(recs)))) == 3
    stamped = ["2026-11-29T13:03:37Z ERROR one", "2026-11-29T13:03:37Z ERROR two"]
    assert len(list(group_entries(lines(stamped)))) == 2


def test_what_starts_a_record():
    assert starts_record("[App] 1 - ERROR x") and starts_record('{"level":50}') and starts_record("ERROR boom")
    for cont in ["    at f (a.js:1:2)", '  "name": "X"', '"type": "XError",', "}", "{", "caused by: XError: y",
                 "XError: y", "TypeError", "    ... 3 more"]:
        assert not starts_record(cont), cont


def test_aws_source_joins_the_lines_of_one_entry():
    session = boto3.session.Session(aws_access_key_id="x", aws_secret_access_key="y", region_name="us-east-1")
    logs = make_client(session, "logs", "us-east-1")
    stub = Stubber(logs)
    stub.activate()
    page1 = [{"message": x, "timestamp": T, "logStreamName": "web/1"} for x in ENTRY[:5]]
    page2 = [{"message": x, "timestamp": T + 1, "logStreamName": "web/1"} for x in ENTRY[5:]]
    later = [{"message": x, "timestamp": T + 60_000, "logStreamName": "web/1"} for x in ENTRY[1:]]
    stub.add_response("filter_log_events", {"events": page1, "nextToken": "t"}, {"logGroupName": "g", "startTime": ANY,
                      "endTime": ANY, "filterPattern": ANY})
    stub.add_response("filter_log_events", {"events": page2 + later}, {"logGroupName": "g", "startTime": ANY,
                      "endTime": ANY, "filterPattern": ANY, "nextToken": "t"})
    s = AwsSource(AwsSourceConfig(region="us-east-1", log_groups=[LogGroup("g")]), {"max_events_per_source": 100},
                  clients={"logs": logs})
    evs = s.events(Window(NOW - timedelta(minutes=60), NOW))
    stub.assert_no_pending_responses()
    assert len(evs) == 2  # the same error twice, not 16 lines
    assert len({e.fingerprint for e in evs}) == 1
    assert evs[0].error_class == "AccessDeniedException" and evs[0].stem == "AccessDeniedException: Forbidden"
