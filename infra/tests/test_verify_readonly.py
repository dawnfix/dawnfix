"""verify_readonly against stubbed IAM (botocore Stubber; no network, no credentials)."""
import json
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

import boto3
import pytest
from botocore.stub import ANY, Stubber

import cfn_yaml
import verify_readonly as vr

ROLE = "arn:aws:iam::123456789012:role/dawnfix-read"
TEMPLATE = Path(__file__).resolve().parents[1] / "aws" / "dawnfix-read-role.yaml"
GOOD_TRUST = {
    "Version": "2012-10-17",
    "Statement": [{
        "Effect": "Allow",
        "Principal": {"Federated": "arn:aws:iam::123456789012:oidc-provider/token.actions.githubusercontent.com"},
        "Action": "sts:AssumeRoleWithWebIdentity",
        "Condition": {"StringEquals": {
            "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
            "token.actions.githubusercontent.com:sub": "repo:example-org/example-app:ref:refs/heads/main",
        }},
    }],
}


def template_policy(**params):
    (doc,) = cfn_yaml.deployed(TEMPLATE, "ReadRole", **params)[0].values()
    return doc


def iam_client():
    return boto3.client("iam", region_name="us-east-1", aws_access_key_id="x",
                        aws_secret_access_key="x", aws_session_token="x")


def results(decisions: dict) -> dict:
    return {"EvaluationResults": [
        {"EvalActionName": a, "EvalResourceName": "*", "EvalDecision": d} for a, d in decisions.items()
    ], "IsTruncated": False}


class FakeIam:
    """Builds the exact Stubber call sequence verify() makes."""

    def __init__(self, allowed=(), denied_reads=(), inline=None, attached=(), trust=GOOD_TRUST, log_groups=(),
                 profile=vr.DEFAULT_PROFILE, role=ROLE, outside=(), outside_allowed=()):
        self.client = iam_client()
        self.stub = Stubber(self.client)
        reads = profile.required + profile.expected
        unscoped = [a for a in reads if a not in profile.log_group_scoped]
        scoped = [a for a in reads if a in profile.log_group_scoped]
        log_writes = [a for a in profile.writes if a.startswith("logs:")]
        if not scoped:
            log_groups = ()
        role_name = role.rsplit("/", 1)[1]

        def decide(actions):
            return {a: ("allowed" if (a in allowed or (a in reads and a not in denied_reads)) else "implicitDeny")
                    for a in actions}

        first = list(profile.writes) + unscoped
        self.stub.add_response("simulate_principal_policy", results(decide(first)),
                               {"PolicySourceArn": role, "ActionNames": first, "ResourceArns": ["*"]})
        for g in log_groups:
            arn = f"arn:aws:logs:us-east-1:123456789012:log-group:{g}"
            acts = scoped + log_writes
            self.stub.add_response("simulate_principal_policy", results(decide(acts)),
                                   {"PolicySourceArn": role, "ActionNames": acts, "ResourceArns": [arn]})
        for g in outside:
            arn = f"arn:aws:logs:us-east-1:123456789012:log-group:{g}"
            self.stub.add_response("simulate_principal_policy", results(
                {a: ("allowed" if g in outside_allowed else "implicitDeny") for a in scoped}),
                {"PolicySourceArn": role, "ActionNames": scoped, "ResourceArns": [arn]})
        inline = {"dawnfix-read-only": template_policy()} if inline is None else inline
        self.stub.add_response("list_role_policies", {"PolicyNames": list(inline), "IsTruncated": False},
                               {"RoleName": role_name})
        for name, doc in inline.items():
            self.stub.add_response("get_role_policy", {
                "RoleName": role_name, "PolicyName": name,
                "PolicyDocument": urllib.parse.quote(json.dumps(doc))},
                {"RoleName": role_name, "PolicyName": name})
        self.stub.add_response("list_attached_role_policies", {
            "AttachedPolicies": [{"PolicyName": n, "PolicyArn": f"arn:aws:iam::123456789012:policy/{n}"} for n, _ in attached],
            "IsTruncated": False}, {"RoleName": role_name})
        for n, doc in attached:
            parn = f"arn:aws:iam::123456789012:policy/{n}"
            self.stub.add_response("get_policy", {"Policy": {"PolicyName": n, "Arn": parn, "DefaultVersionId": "v3"}},
                                   {"PolicyArn": parn})
            self.stub.add_response("get_policy_version", {"PolicyVersion": {
                "Document": urllib.parse.quote(json.dumps(doc)), "VersionId": "v3", "IsDefaultVersion": True}},
                {"PolicyArn": parn, "VersionId": "v3"})
        self.stub.add_response("get_role", {"Role": {
            "Path": "/", "RoleName": role_name, "RoleId": "AROAEXAMPLEEXAMPLE1234", "Arn": role,
            "CreateDate": datetime(2026, 10, 27, tzinfo=timezone.utc),
            "AssumeRolePolicyDocument": urllib.parse.quote(json.dumps(trust))}},
            {"RoleName": role_name})
        self.stub.activate()

    def done(self):
        self.stub.assert_no_pending_responses()


def test_template_role_passes(capsys):
    f = FakeIam(log_groups=["my-api-prod"])
    rc = vr.main([ROLE, "--log-group", "my-api-prod"], iam=f.client)
    f.done()
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "read-only, OK" in out


def test_outside_log_groups_must_be_denied(capsys):
    # A staging role in an account shared with production: staging's groups readable, production's not.
    staging, prod = ["/ecs/staging/api", "/aws/lambda/staging-billing"], ["/ecs/prod/api", "/aws/lambda/prod-billing"]
    f = FakeIam(log_groups=staging, outside=prod)
    args = [ROLE] + [x for g in staging for x in ("--log-group", g)] + [x for g in prod for x in ("--outside-log-group", g)]
    rc = vr.main(args, iam=f.client)
    f.done()
    first = capsys.readouterr().out
    assert rc == 0 and "read-only, OK" in first, first
    f = FakeIam(log_groups=staging, outside=prod, outside_allowed={"/aws/lambda/prod-billing"})
    rc = vr.main(args + ["--json"], iam=f.client)
    f.done()
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and not out["ok"]
    assert out["outside_reads"] == ["logs:FilterLogEvents on /aws/lambda/prod-billing"]


def test_without_log_groups_scoped_reads_are_reported_unchecked():
    f = FakeIam()
    report = vr.verify(f.client, ROLE)
    f.done()
    assert report.ok
    assert report.unchecked and "logs:FilterLogEvents" in report.unchecked[0]


@pytest.mark.parametrize("write", ["logs:DeleteLogGroup", "cloudwatch:PutMetricAlarm", "iam:CreateAccessKey",
                                   "s3:PutObject", "ec2:TerminateInstances", "secretsmanager:GetSecretValue"])
def test_allowed_write_is_refused(write, capsys):
    f = FakeIam(allowed={write})
    rc = vr.main([ROLE, "--json"], iam=f.client)
    f.done()
    report = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert report["allowed_writes"] == [f"{write} on *"]


def test_log_write_scoped_to_a_group_is_caught():
    f = FakeIam(allowed={"logs:PutLogEvents"}, log_groups=["my-api-prod"])
    report = vr.verify(f.client, ROLE, ["my-api-prod"])
    f.done()
    assert "logs:PutLogEvents on my-api-prod" in report.allowed_writes
    assert not report.ok


def test_missing_required_read_is_refused():
    f = FakeIam(denied_reads={"cloudwatch:GetMetricData"})
    report = vr.verify(f.client, ROLE)
    f.done()
    assert report.denied_required == ["cloudwatch:GetMetricData on *"]
    assert not report.ok


# The 0.5.0 template's grants that read past LogGroupPrefix (Logs Insights results of any
# principal's query in the account). A role that still has them is refused.
OLD_050_STATEMENTS = [
    {"Effect": "Allow", "Action": ["logs:FilterLogEvents", "logs:GetLogEvents", "logs:StartQuery"],
     "Resource": "arn:aws:logs:*:123456789012:log-group:*"},
    {"Effect": "Allow", "Action": ["logs:Describe*", "logs:StopQuery", "logs:GetQueryResults"], "Resource": "*"},
]


@pytest.mark.parametrize("read", ["logs:GetQueryResults", "logs:DescribeQueries", "logs:StartQuery", "logs:GetLogRecord"])
def test_logs_insights_reads_are_refused(read):
    f = FakeIam(allowed={read})
    report = vr.verify(f.client, ROLE)
    f.done()
    assert report.allowed_writes == [f"{read} on *"]
    assert not report.ok


def test_logs_insights_on_a_log_group_is_refused():
    f = FakeIam(allowed={"logs:StartQuery"}, log_groups=["my-api-prod"])
    report = vr.verify(f.client, ROLE, ["my-api-prod"])
    f.done()
    assert "logs:StartQuery on my-api-prod" in report.allowed_writes


def test_the_050_template_policy_fails_the_scan():
    found = vr.extra_grants([("inline:dawnfix-read-only", {"Statement": OLD_050_STATEMENTS})])
    assert found == [f"inline:dawnfix-read-only: {a}" for a in
                     ("logs:StartQuery", "logs:Describe*", "logs:StopQuery", "logs:GetQueryResults")]


def test_resource_scoped_write_grant_found_by_policy_scan():
    # The simulator would say implicitDeny for s3:PutObject on "*"; the scan still sees it.
    bucket = {"Statement": [{"Effect": "Allow", "Action": "s3:PutObject", "Resource": "arn:aws:s3:::uploads/*"}]}
    f = FakeIam(attached=[("uploads-writer", bucket)])
    report = vr.verify(f.client, ROLE)
    f.done()
    assert report.extra_grants == ["attached:uploads-writer: s3:PutObject"]
    assert not report.ok


def test_not_action_and_wildcards_are_refused():
    doc = {"Statement": [
        {"Effect": "Allow", "NotAction": "iam:*", "Resource": "*"},
        {"Effect": "Allow", "Action": ["logs:*", "cloudwatch:Get*"], "Resource": "*"},
        {"Effect": "Deny", "Action": "*", "Resource": "*"},
    ]}
    found = vr.extra_grants([("inline:x", doc)])
    assert found == ["inline:x: Allow with NotAction (grants everything not listed)", "inline:x: logs:*"]


def test_trust_without_sub_is_refused():
    trust = json.loads(json.dumps(GOOD_TRUST))
    del trust["Statement"][0]["Condition"]["StringEquals"]["token.actions.githubusercontent.com:sub"]
    f = FakeIam(trust=trust)
    report = vr.verify(f.client, ROLE)
    f.done()
    assert any("without a sub condition" in p for p in report.trust_problems)
    assert not report.ok


def test_trust_with_org_wildcard_is_refused():
    trust = json.loads(json.dumps(GOOD_TRUST))
    cond = trust["Statement"][0]["Condition"]
    sub = cond["StringEquals"].pop("token.actions.githubusercontent.com:sub")
    cond["StringLike"] = {"token.actions.githubusercontent.com:sub": "repo:example-org/*:*"}
    assert sub
    assert vr.trust_problems(trust) == ["sub condition 'repo:example-org/*:*' (StringLike) is not pinned to one repository"]


def test_trust_any_principal_is_refused():
    assert vr.trust_problems({"Statement": [{"Effect": "Allow", "Principal": "*", "Action": "sts:AssumeRole"}]}) \
        == ["trust policy allows any principal"]


def test_simulation_follows_pagination():
    client = iam_client()
    stub = Stubber(client)
    stub.add_response("simulate_principal_policy", {
        "EvaluationResults": [{"EvalActionName": "a:One", "EvalResourceName": "*", "EvalDecision": "allowed"}],
        "IsTruncated": True, "Marker": "m1"}, {"PolicySourceArn": ROLE, "ActionNames": ANY, "ResourceArns": ["*"]})
    stub.add_response("simulate_principal_policy", {
        "EvaluationResults": [{"EvalActionName": "a:Two", "EvalResourceName": "*", "EvalDecision": "explicitDeny"}],
        "IsTruncated": False}, {"PolicySourceArn": ROLE, "ActionNames": ANY, "ResourceArns": ["*"], "Marker": "m1"})
    with stub:
        assert vr.simulate(client, ROLE, ["a:One", "a:Two"]) == {"a:One": "allowed", "a:Two": "explicitDeny"}
    stub.assert_no_pending_responses()


def test_aws_error_exits_2(capsys):
    client = iam_client()
    stub = Stubber(client)
    stub.add_client_error("simulate_principal_policy", service_error_code="AccessDenied", http_status_code=403)
    with stub:
        rc = vr.main([ROLE], iam=client)
    assert rc == 2
    assert "AccessDenied" in capsys.readouterr().err


@pytest.mark.parametrize("arn", ["", "arn:aws:iam::123:user/bob", "arn:aws:s3:::bucket", "dawnfix-read"])
def test_bad_arn_exits_2(arn):
    assert vr.main([arn], iam=object()) == 2


def test_role_with_path_and_partition():
    assert vr.parse_role_arn("arn:aws-us-gov:iam::123456789012:role/ci/dawnfix-read") == \
        ("aws-us-gov", "123456789012", "dawnfix-read")


@pytest.mark.parametrize("action,ok", [
    ("logs:FilterLogEvents", True), ("LOGS:DescribeLogGroups", True), ("logs:GetLogEvents", True),
    ("cloudwatch:GetMetricData", True), ("elasticloadbalancing:DescribeTargetHealth", True),
    # Logs Insights results are not scoped to a log group: refused, and so is any pattern
    # that covers them.
    ("logs:Describe*", False), ("logs:Get*", False), ("logs:GetQueryResults", False),
    ("logs:DescribeQueries", False), ("logs:StartQuery", False), ("logs:StopQuery", False),
    ("logs:GetLogRecord", False),
    ("logs:*", False), ("logs:D*", False), ("*", False), ("logs:PutLogEvents", False),
    ("cloudwatch:PutMetricAlarm", False), ("s3:GetObject", False), ("elasticloadbalancing:*", False),
])
def test_action_is_read_only(action, ok):
    assert vr.action_is_read_only(action) is ok


def test_write_list_is_disjoint_from_read_scope():
    assert not [a for a in vr.WRITE_ACTIONS if vr.action_is_read_only(a)]
    assert all(vr.action_is_read_only(a) for a in vr.REQUIRED_READ_ACTIONS + vr.EXPECTED_READ_ACTIONS)


def test_required_reads_match_what_core_calls():
    core = pytest.importorskip("dawnfix_core.sources.aws")
    assert sorted(a.split(":", 1)[1] for a in vr.REQUIRED_READ_ACTIONS) == sorted(core.READ_ONLY_OPERATIONS)


# M1 (security review 29 Nov 2026): the main dawnfix role's trust is held to the template's
# exact form, like Parity and Receipt. Each of these passed before 0.7.0.
_WILDCARD_STATEMENT = {
    "Effect": "Allow", "Action": "sts:AssumeRoleWithWebIdentity",
    "Principal": {"Federated": "arn:aws:iam::123456789012:oidc-provider/token.actions.githubusercontent.com"},
    "Condition": {"StringLike": {"token.actions.githubusercontent.com:sub": "repo:example-org/example-app:*",
                                 "token.actions.githubusercontent.com:aud": "*"}},
}


@pytest.mark.parametrize("trust,why", [
    ({"Statement": [_WILDCARD_STATEMENT]}, "not the template's exact form"),
    ({"Statement": [_WILDCARD_STATEMENT]}, "aud is not exactly"),
    ({"Statement": [GOOD_TRUST["Statement"][0],
                    {"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"AWS": "arn:aws:iam::999999999999:root"}}]},
     "principal other than"),
    ({"Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"Service": "ec2.amazonaws.com"}}]},
     "principal other than"),
    ({"Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"Service": "ec2.amazonaws.com"}}]},
     "does not trust GitHub, GitLab or Bitbucket OIDC"),
])
def test_dawnfix_role_trust_is_strict(trust, why):
    f = FakeIam(trust=trust)
    report = vr.verify(f.client, ROLE)
    f.done()
    assert any(why in p for p in report.trust_problems), report.trust_problems
    assert not report.ok


def test_dawnfix_role_accepts_the_workflow_bound_subject():
    trust = json.loads(json.dumps(GOOD_TRUST))
    cond = trust["Statement"][0]["Condition"]
    cond["StringEquals"].pop("token.actions.githubusercontent.com:sub")
    cond["StringLike"] = {"token.actions.githubusercontent.com:sub":
                          "repo:example-org/example-app:ref:refs/heads/main:job_workflow_ref:"
                          "dawnfix/dawnfix/.github/workflows/dawnfix.yml@*"}
    assert vr.trust_problems(trust, **_profile_trust_args()) == []
    # The bound form with another workflow, or a wildcard elsewhere, is refused.
    cond["StringLike"]["token.actions.githubusercontent.com:sub"] = \
        "repo:example-org/example-app:ref:refs/heads/main:job_workflow_ref:*"
    assert vr.trust_problems(trust, **_profile_trust_args())


def _profile_trust_args():
    p = vr.DEFAULT_PROFILE
    return dict(oidc_sub=p.oidc_sub, oidc_sub_form=p.oidc_sub_form, other_oidc=p.other_oidc, oidc_sub_like=p.oidc_sub_like)
