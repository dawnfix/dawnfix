"""verify_readonly against the roles the real templates deploy, rendered with their parameters
(cfn_yaml.deployed) and evaluated by a small IAM model: an Allow matches when an action
pattern and a resource pattern match, literally, as iam:SimulatePrincipalPolicy compares them
(a grant on arn:...:alarm:staging-* is implicitDeny on "*", which is how 0.5.3 refused a role
deployed with AlarmNamePrefix). Covers AlarmNamePrefix / --alarm-prefix, ReadAlarms=false /
--no-alarms, and Parity's IncludeLambdaEnv / IncludeEcsEnv with --no-lambda-env / --no-ecs-env."""
import fnmatch
import json
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

import pytest

import cfn_yaml
import verify_readonly as vr

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = {
    "github": ROOT / "infra" / "aws" / "dawnfix-read-role.yaml",
    "gitlab": ROOT / "infra" / "aws" / "dawnfix-read-role-gitlab.yaml",
    "bitbucket": ROOT / "infra" / "aws" / "dawnfix-read-role-bitbucket.yaml",
}
PARITY_TEMPLATE = ROOT / "parity" / "iam" / "parity-role.yaml"
ROLE = "arn:aws:iam::123456789012:role/dawnfix-read"
PARITY_ROLE = "arn:aws:iam::123456789012:role/dawnfix-parity"
GITHUB_TRUST = {"Version": "2012-10-17", "Statement": [{
    "Effect": "Allow", "Action": "sts:AssumeRoleWithWebIdentity",
    "Principal": {"Federated": cfn_yaml.PROVIDER},
    "Condition": {"StringEquals": {"token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
                                   "token.actions.githubusercontent.com:sub": "repo:example-org/example-app:ref:refs/heads/main"}},
}]}


class PolicyIam:
    """The IAM calls verify() makes, answered from policy documents (no network)."""

    def __init__(self, role_arn, inline, trust):
        self.role_arn, self.inline, self.trust = role_arn, inline, trust
        self.simulated = []  # (action, resource) pairs asked

    @staticmethod
    def _matches(patterns, value, case=True):
        vals = patterns if isinstance(patterns, list) else [patterns]
        if case:
            return any(fnmatch.fnmatchcase(value, p) for p in vals)
        return any(fnmatch.fnmatchcase(value.lower(), p.lower()) for p in vals)

    def decide(self, action, resource):
        decision = "implicitDeny"
        for doc in self.inline.values():
            for st in doc["Statement"]:
                if self._matches(st["Action"], action, case=False) and self._matches(st["Resource"], resource):
                    if st["Effect"] == "Deny":
                        return "explicitDeny"
                    decision = "allowed"
        return decision

    def simulate_principal_policy(self, PolicySourceArn, ActionNames, ResourceArns, **_):
        assert PolicySourceArn == self.role_arn
        (res,) = ResourceArns
        self.simulated += [(a, res) for a in ActionNames]
        return {"EvaluationResults": [{"EvalActionName": a, "EvalResourceName": res, "EvalDecision": self.decide(a, res)}
                                      for a in ActionNames], "IsTruncated": False}

    def list_role_policies(self, RoleName, **_):
        return {"PolicyNames": list(self.inline), "IsTruncated": False}

    def get_role_policy(self, RoleName, PolicyName):
        return {"PolicyDocument": urllib.parse.quote(json.dumps(self.inline[PolicyName]))}

    def list_attached_role_policies(self, RoleName, **_):
        return {"AttachedPolicies": [], "IsTruncated": False}

    def get_role(self, RoleName):
        return {"Role": {"RoleName": RoleName, "Arn": self.role_arn, "CreateDate": datetime(2026, 11, 28, tzinfo=timezone.utc),
                         "AssumeRolePolicyDocument": urllib.parse.quote(json.dumps(self.trust))}}


def read_role(host="github", **params):
    inline, _ = cfn_yaml.deployed(TEMPLATES[host], "ReadRole", **params)
    return PolicyIam(ROLE, inline, GITHUB_TRUST)


def run(iam, *args, capsys):
    rc = vr.main([iam.role_arn, "--json", *args], iam=iam)
    return rc, json.loads(capsys.readouterr().out)


def test_simulation_matches_resources_literally():
    iam = read_role(AlarmNamePrefix="staging-")
    assert iam.decide("cloudwatch:DescribeAlarms", "*") == "implicitDeny"
    assert iam.decide("cloudwatch:DescribeAlarms", "arn:aws:cloudwatch:eu-west-1:123456789012:alarm:staging-api-5xx") == "allowed"
    assert iam.decide("cloudwatch:DescribeAlarms", "arn:aws:cloudwatch:eu-west-1:123456789012:alarm:prod-api-5xx") == "implicitDeny"


@pytest.mark.parametrize("host", list(TEMPLATES))
def test_default_role_reads_every_alarm_and_passes(host, capsys):
    rc, out = run(read_role(host), capsys=capsys)
    assert rc == 0 and out["ok"], out
    assert out["alarm_scope"] == "*"
    assert any("every alarm" in n for n in out["notes"])


@pytest.mark.parametrize("host", list(TEMPLATES))
def test_alarm_name_prefix_role_passes_without_options(host, capsys):
    # 0.5.3 refused this role: "required read actions denied: cloudwatch:DescribeAlarms on *".
    iam = read_role(host, AlarmNamePrefix="staging-")
    rc, out = run(iam, "--region", "eu-west-1", capsys=capsys)
    assert rc == 0 and out["ok"], out
    assert out["denied_required"] == [] and out["outside_reads"] == []
    assert out["alarm_scope"] == "prefix:staging-"
    # Read from the policy, checked inside the prefix and outside it.
    assert ("cloudwatch:DescribeAlarms", "arn:aws:cloudwatch:eu-west-1:123456789012:alarm:staging-dawnfix-verify-probe") in iam.simulated
    assert ("cloudwatch:DescribeAlarms",
            "arn:aws:cloudwatch:eu-west-1:123456789012:alarm:dawnfix-verify-outside-alarm-prefix") in iam.simulated


def test_alarm_prefix_option_requires_the_scope(capsys):
    rc, out = run(read_role(AlarmNamePrefix="staging-"), "--alarm-prefix", "staging-", capsys=capsys)
    assert rc == 0 and out["ok"] and out["alarm_scope"] == "prefix:staging-", out
    text_rc = vr.main([ROLE, "--alarm-prefix", "staging-"], iam=read_role(AlarmNamePrefix="staging-"))
    text = capsys.readouterr().out
    assert text_rc == 0 and "alarms: only those named staging-* (AlarmNamePrefix)" in text


def test_alarm_prefix_option_refuses_an_unscoped_role(capsys):
    # Deployed without AlarmNamePrefix: it reads alarms outside staging- too.
    rc, out = run(read_role(), "--alarm-prefix", "staging-", capsys=capsys)
    assert rc == 1 and not out["ok"]
    assert out["outside_reads"] == [
        "cloudwatch:DescribeAlarms granted on * (inline:dawnfix-read-only): wider than, or other than, alarms named staging-*",
        "cloudwatch:DescribeAlarms on * (outside staging-*)",
        "cloudwatch:DescribeAlarms on alarm dawnfix-verify-outside-alarm-prefix (outside staging-*)"]


def test_alarm_prefix_option_refuses_another_prefix(capsys):
    rc, out = run(read_role(AlarmNamePrefix="staging-"), "--alarm-prefix", "prod-", capsys=capsys)
    assert rc == 1
    assert out["denied_required"] == ["cloudwatch:DescribeAlarms on alarms named prod-* (is the role's AlarmNamePrefix 'prod-'?)"]


def test_outside_alarm_name_never_starts_with_the_prefix():
    for prefix in ("d", "dawnfix-", "dawnfix-verify-outside-alarm-prefix", "x"):
        assert not vr.outside_alarm_name(prefix).startswith(prefix)


@pytest.mark.parametrize("host", list(TEMPLATES))
def test_read_alarms_false_drops_the_grant_and_passes_with_no_alarms(host, capsys):
    iam = read_role(host, ReadAlarms="false")
    assert not any("cloudwatch:DescribeAlarms" in st["Action"] for doc in iam.inline.values() for st in doc["Statement"])
    rc, out = run(iam, "--no-alarms", capsys=capsys)
    assert rc == 0 and out["ok"] and out["alarm_scope"] == "off", out


def test_read_alarms_false_without_the_option_says_what_to_pass(capsys):
    rc, out = run(read_role(ReadAlarms="false"), capsys=capsys)
    assert rc == 1
    (msg,) = out["denied_required"]
    assert msg.startswith("cloudwatch:DescribeAlarms on *") and "--no-alarms" in msg and "--alarm-prefix" in msg


def test_no_alarms_refuses_a_role_that_still_reads_every_alarm(capsys):
    # Fail closed: "off" means no grant at all, proven by simulation and by the policy scan.
    rc, out = run(read_role(), "--no-alarms", capsys=capsys)
    assert rc == 1 and out["alarm_scope"] == "*"
    assert any(w.startswith("cloudwatch:DescribeAlarms on * (--no-alarms") for w in out["allowed_writes"])
    assert any("ReadAlarms=false grants none" in g for g in out["extra_grants"])


def test_no_alarms_refuses_a_prefix_scoped_role(capsys):
    # Denied on "*", but the policy's prefix is probed too.
    iam = read_role(AlarmNamePrefix="staging-")
    rc, out = run(iam, "--no-alarms", capsys=capsys)
    assert rc == 1 and out["alarm_scope"] == "*"
    assert any("alarm:staging-dawnfix-verify-probe (--no-alarms" in w for w in out["allowed_writes"])
    probes = {r for a, r in iam.simulated if a == "cloudwatch:DescribeAlarms"}
    assert "arn:aws:cloudwatch:us-east-1:123456789012:alarm:dawnfix-verify-outside-alarm-prefix" in probes


def custom_role(*statements):
    return PolicyIam(ROLE, {"dawnfix-read-only": {"Version": "2012-10-17", "Statement": [
        *cfn_yaml.deployed(TEMPLATES["github"], "ReadRole", ReadAlarms="false")[0]["dawnfix-read-only"]["Statement"],
        *statements]}}, GITHUB_TRUST)


def alarms_on(resource, action="cloudwatch:DescribeAlarms"):
    return {"Effect": "Allow", "Action": [action], "Resource": resource}


STAGING = "arn:aws:cloudwatch:*:123456789012:alarm:staging-*"
PROD = "arn:aws:cloudwatch:*:123456789012:alarm:prod-*"


@pytest.mark.parametrize("extra", [
    alarms_on(STAGING, "cloudwatch:Describe*"),        # a wildcard action still grants DescribeAlarms
    alarms_on(PROD, "cloudwatch:DescribeAlarms"),
])
def test_no_alarms_refuses_any_grant(extra, capsys):
    rc, out = run(custom_role(extra), "--no-alarms", capsys=capsys)
    assert rc == 1 and out["alarm_scope"] == "*", out


@pytest.mark.parametrize("statements,why", [
    ([alarms_on(STAGING), alarms_on("*", "cloudwatch:Describe*")], "granted on *"),   # prefix plus "*"
    ([alarms_on(STAGING), alarms_on(PROD)], f"granted on {PROD}"),                     # a second prefix
    ([alarms_on("arn:aws:cloudwatch:*:123456789012:alarm:q*")], "alarm:q*"),     # wider than staging-
    ([alarms_on("arn:aws:cloudwatch:*:999999999999:alarm:staging-*")], "999999999999"),  # another account
])
def test_alarm_prefix_refuses_every_other_grant(statements, why, capsys):
    rc, out = run(custom_role(*statements), "--alarm-prefix", "staging-", capsys=capsys)
    assert rc == 1, out
    assert any(why in r for r in out["outside_reads"]), out["outside_reads"]


def test_alarm_prefix_accepts_the_exact_grant_in_the_region_too(capsys):
    rc, out = run(custom_role(alarms_on("arn:aws:cloudwatch:us-east-1:123456789012:alarm:staging-*")),
                  "--alarm-prefix", "staging-", capsys=capsys)
    assert rc == 0 and out["ok"], out


@pytest.mark.parametrize("statements", [
    [alarms_on(STAGING), alarms_on(PROD)],                       # two prefixes
    [alarms_on(STAGING), alarms_on("*", "cloudwatch:*")],        # a prefix plus every alarm
])
def test_without_options_several_scopes_are_refused(statements, capsys):
    rc, out = run(custom_role(*statements), capsys=capsys)
    assert rc == 1, out
    assert any("several scopes" in r for r in out["outside_reads"]), out


@pytest.mark.parametrize("args", [["--alarm-prefix", "staging-", "--no-alarms"], ["--alarm-prefix", "staging-*"],
                                  ["--profile", "fleet", "--no-alarms"], ["--no-lambda-env"]])
def test_bad_alarm_and_env_options_exit_2(args, capsys):
    assert vr.main([ROLE, *args], iam=read_role()) == 2


# Parity: IncludeLambdaEnv / IncludeEcsEnv.

def parity_role(**params):
    inline, trust = cfn_yaml.deployed(PARITY_TEMPLATE, "ParityRole", **params)
    return PolicyIam(PARITY_ROLE, inline, trust)


def parity_granted(iam):
    return {a for doc in iam.inline.values() for st in doc["Statement"] for a in st["Action"]}


def test_parity_template_opt_outs_drop_the_env_reads():
    assert {"lambda:ListFunctions", "ecs:DescribeTaskDefinition"} <= parity_granted(parity_role())
    no_lambda = parity_granted(parity_role(IncludeLambdaEnv="false"))
    assert "lambda:ListFunctions" not in no_lambda and "ecs:DescribeTaskDefinition" in no_lambda
    no_ecs = parity_granted(parity_role(IncludeEcsEnv="false"))
    assert not {a for a in no_ecs if a.startswith("ecs:")} and "lambda:ListFunctions" in no_ecs
    neither = parity_granted(parity_role(IncludeLambdaEnv="false", IncludeEcsEnv="false"))
    assert neither == {"ssm:DescribeParameters", "secretsmanager:ListSecrets", "secretsmanager:DescribeSecret",
                       "sts:GetCallerIdentity", "cloudtrail:LookupEvents"}


@pytest.mark.parametrize("params,flags", [
    ({}, []),
    ({"IncludeLambdaEnv": "false"}, ["--no-lambda-env"]),
    ({"IncludeEcsEnv": "false"}, ["--no-ecs-env"]),
    ({"IncludeLambdaEnv": "false", "IncludeEcsEnv": "false"}, ["--no-lambda-env", "--no-ecs-env"]),
])
def test_parity_role_passes_with_matching_flags(params, flags, capsys):
    rc, out = run(parity_role(**params), "--profile", "parity", *flags, capsys=capsys)
    assert rc == 0 and out["ok"], out


def test_parity_flag_refuses_a_role_that_still_reads_lambda_env(capsys):
    rc, out = run(parity_role(), "--profile", "parity", "--no-lambda-env", capsys=capsys)
    assert rc == 1
    assert "lambda:ListFunctions on *" in out["allowed_writes"]
    assert "inline:dawnfix-parity-read-only: lambda:ListFunctions" in out["extra_grants"]


def test_parity_role_without_lambda_needs_the_flag(capsys):
    rc, out = run(parity_role(IncludeLambdaEnv="false"), "--profile", "parity", capsys=capsys)
    assert rc == 1 and out["denied_required"] == [
        "lambda:ListFunctions on * (deployed with IncludeLambdaEnv=false? pass --no-lambda-env)"]
