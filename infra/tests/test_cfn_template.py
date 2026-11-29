"""Structural checks on infra/aws/dawnfix-read-role.yaml (stand-in for cfn-lint)."""
import re
from pathlib import Path

import pytest

import cfn_yaml
import verify_readonly as vr

TEMPLATE = Path(__file__).resolve().parents[1] / "aws" / "dawnfix-read-role.yaml"
PSEUDO = {"AWS::AccountId", "AWS::Partition", "AWS::Region", "AWS::StackName", "AWS::StackId",
          "AWS::URLSuffix", "AWS::NoValue", "AWS::NotificationARNs"}


@pytest.fixture(scope="module")
def t():
    return cfn_yaml.load(TEMPLATE)


def _walk(node):
    yield node
    if isinstance(node, dict):
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def test_top_level(t):
    assert t["AWSTemplateFormatVersion"] == "2010-09-09"
    assert set(t) <= {"AWSTemplateFormatVersion", "Description", "Metadata", "Parameters",
                      "Rules", "Conditions", "Resources", "Outputs"}
    assert {"GitHubOrg", "GitHubRepo", "Branch", "Environment", "SubjectPrefix", "CreateOIDCProvider",
            "ExistingOIDCProviderArn", "LogGroupPrefix", "AlarmNamePrefix"} <= set(t["Parameters"])
    assert t["Parameters"]["Branch"]["Default"] == "main"
    # L3 (security review 29 Nov 2026): no default, so "*" (every log group) is never implied.
    assert "Default" not in t["Parameters"]["LogGroupPrefix"]
    assert t["Parameters"]["BindWorkflow"]["Default"] == "false"
    assert t["Parameters"]["CreateOIDCProvider"]["AllowedValues"] == ["true", "false"]


def test_references_resolve(t):
    names = set(t["Parameters"]) | set(t["Resources"]) | PSEUDO
    conditions = set(t["Conditions"])
    for node in _walk(t):
        if not isinstance(node, dict):
            continue
        if "Ref" in node:
            assert node["Ref"] in names, node
        if "Fn::GetAtt" in node:
            assert node["Fn::GetAtt"][0] in t["Resources"], node
        if "Fn::If" in node:
            assert node["Fn::If"][0] in conditions, node
        if "Fn::Sub" in node and isinstance(node["Fn::Sub"], str):
            for var in re.findall(r"\$\{([^}!]+)\}", node["Fn::Sub"]):
                assert var in names, var
        if "Fn::Sub" in node and isinstance(node["Fn::Sub"], list):
            text, local = node["Fn::Sub"]
            for var in re.findall(r"\$\{([^}!]+)\}", text):
                assert var in names or var in local, var
    for name, res in t["Resources"].items():
        if "Condition" in res:
            assert res["Condition"] in conditions, name


def test_parameter_patterns_compile_and_accept_defaults(t):
    for name, p in t["Parameters"].items():
        if "AllowedPattern" in p:
            rx = re.compile(p["AllowedPattern"])
            if "Default" in p:
                assert rx.fullmatch(p["Default"]), name
    rx = re.compile(t["Parameters"]["LogGroupPrefix"]["AllowedPattern"])
    assert rx.fullmatch("ecs-*") and rx.fullmatch("/aws/lambda/api-*")
    assert not rx.fullmatch("ecs-api")  # must end in *


def test_existing_provider_rule(t):
    rule = t["Rules"]["ExistingProviderGiven"]
    assert rule["RuleCondition"] == {"Fn::Equals": [{"Ref": "CreateOIDCProvider"}, "false"]}
    assert rule["Assertions"][0]["Assert"] == {"Fn::Not": [{"Fn::Equals": [{"Ref": "ExistingOIDCProviderArn"}, ""]}]}


def test_trust_policy(t):
    role = t["Resources"]["ReadRole"]["Properties"]
    assert role["MaxSessionDuration"] == 3600
    (st,) = role["AssumeRolePolicyDocument"]["Statement"]
    assert st["Action"] == "sts:AssumeRoleWithWebIdentity"
    assert st["Principal"]["Federated"] == {"Fn::If": ["CreateProvider", {"Ref": "GitHubOIDCProvider"},
                                                      {"Ref": "ExistingOIDCProviderArn"}]}
    eq = st["Condition"]["StringEquals"]
    assert eq["token.actions.githubusercontent.com:aud"] == "sts.amazonaws.com"
    sub = eq["token.actions.githubusercontent.com:sub"]["Fn::If"]
    assert sub[0] == "BindsWorkflow" and sub[1] == {"Ref": "AWS::NoValue"}
    sub = sub[2]["Fn::If"]
    assert sub[0] == "HasEnvironment"
    repo = {"Repo": {"Fn::If": ["HasSubjectPrefix", {"Ref": "SubjectPrefix"},
                                {"Fn::Sub": "repo:${GitHubOrg}/${GitHubRepo}"}]}}
    assert sub[1] == {"Fn::Sub": ["${Repo}:environment:${Environment}", repo]}
    assert sub[2] == {"Fn::Sub": ["${Repo}:ref:refs/heads/${Branch}", repo]}
    # StringLike only with BindWorkflow=true.
    assert st["Condition"]["StringLike"]["Fn::If"][0] == "BindsWorkflow"
    assert st["Condition"]["StringLike"]["Fn::If"][2] == {"Ref": "AWS::NoValue"}
    provider = t["Resources"]["GitHubOIDCProvider"]
    assert provider["Condition"] == "CreateProvider"
    assert provider["Properties"]["ClientIdList"] == ["sts.amazonaws.com"]


def _policy_actions(t):
    """The statements, each conditional one (Fn::If [cond, statement, AWS::NoValue]) unwrapped."""
    (pol,) = t["Resources"]["ReadRole"]["Properties"]["Policies"]
    return [st["Fn::If"][1] if set(st) == {"Fn::If"} else st for st in pol["PolicyDocument"]["Statement"]]


def test_policy_is_exactly_the_read_set(t):
    actions = sorted(a for st in _policy_actions(t) for a in st["Action"])
    # Exactly what core calls: no Logs Insights, no logs:Describe*, nothing core does not use.
    assert actions == sorted(vr.REQUIRED_READ_ACTIONS)
    assert all(st["Effect"] == "Allow" and "NotAction" not in st for st in _policy_actions(t))
    assert not [a for a in actions if any(x.lower() == a.lower() for x in vr.CROSS_SCOPE_READS)]


def test_alarm_statement_only_with_read_alarms(t):
    (pol,) = t["Resources"]["ReadRole"]["Properties"]["Policies"]
    (wrapped,) = [st for st in pol["PolicyDocument"]["Statement"] if set(st) == {"Fn::If"}]
    cond, st, no = wrapped["Fn::If"]
    assert cond == "ReadsAlarms" and st["Sid"] == "AlarmsInScope" and no == {"Ref": "AWS::NoValue"}
    assert t["Conditions"]["ReadsAlarms"] == {"Fn::Equals": [{"Ref": "ReadAlarms"}, "true"]}
    # Backwards compatible: alarms are read unless ReadAlarms=false.
    assert t["Parameters"]["ReadAlarms"]["Default"] == "true"
    assert t["Parameters"]["ReadAlarms"]["AllowedValues"] == ["true", "false"]
    rule = t["Rules"]["AlarmNamePrefixNeedsAlarms"]
    assert rule["Assertions"][0]["Assert"] == {"Fn::Equals": [{"Ref": "ReadAlarms"}, "true"]}


@pytest.mark.parametrize("params,resource", [
    ({}, "*"),
    ({"AlarmNamePrefix": "staging-"}, "arn:aws:cloudwatch:*:123456789012:alarm:staging-*"),
    ({"ReadAlarms": "false"}, None),
])
def test_rendered_alarm_grant(params, resource):
    (doc,) = cfn_yaml.deployed(TEMPLATE, "ReadRole", **params)[0].values()
    alarms = [st for st in doc["Statement"] if "cloudwatch:DescribeAlarms" in st["Action"]]
    assert [st["Resource"] for st in alarms] == ([resource] if resource else [])
    assert vr.extra_grants([("rendered", doc)]) == []


def test_alarms_scoped_by_prefix_when_given(t):
    st = next(st for st in _policy_actions(t) if st["Sid"] == "AlarmsInScope")
    assert st["Action"] == ["cloudwatch:DescribeAlarms"]
    assert st["Resource"] == {"Fn::If": ["HasAlarmPrefix", {
        "Fn::Sub": "arn:${AWS::Partition}:cloudwatch:*:${AWS::AccountId}:alarm:${AlarmNamePrefix}*"}, "*"]}
    rx = re.compile(t["Parameters"]["AlarmNamePrefix"]["AllowedPattern"])
    assert rx.fullmatch("") and rx.fullmatch("staging-") and rx.fullmatch("my-app/staging/")
    assert not rx.fullmatch("staging-*") and not rx.fullmatch("a b")


def test_subject_prefix_accepts_the_immutable_form_only(t):
    rx = re.compile(t["Parameters"]["SubjectPrefix"]["AllowedPattern"])
    assert rx.fullmatch("")
    assert rx.fullmatch("repo:example-org@12345678/my-app@987654321")
    for bad in ("repo:example-org/my-app", "repo:*@1/x@2", "repo:a@1/b@2:ref:refs/heads/main",
                "repo:a@1/*", "example-org@12345678/x@1"):
        assert not rx.fullmatch(bad), bad


def test_policy_passes_the_verifier_scan(t):
    doc = {"Statement": _policy_actions(t)}
    assert vr.extra_grants([("template", doc)]) == []


def test_policy_covers_what_core_calls(t):
    granted = [a for st in _policy_actions(t) for a in st["Action"]]
    for needed in vr.REQUIRED_READ_ACTIONS:
        assert needed in granted


def _arn(param):
    return {"Fn::Sub": "arn:${AWS::Partition}:logs:*:${AWS::AccountId}:log-group:${%s}" % param}


def test_log_reads_are_scoped_by_up_to_four_prefixes(t):
    scoped = next(st for st in _policy_actions(t) if st["Sid"] == "ReadLogEventsInScope")
    # LogGroupPrefix always; LogGroupPrefix2-4 only when set (AWS::NoValue drops the entry).
    assert scoped["Resource"] == [_arn("LogGroupPrefix")] + [
        {"Fn::If": [f"HasLogGroupPrefix{n}", _arn(f"LogGroupPrefix{n}"), {"Ref": "AWS::NoValue"}]} for n in (2, 3, 4)]
    for n in (2, 3, 4):
        assert t["Conditions"][f"HasLogGroupPrefix{n}"] == {"Fn::Not": [{"Fn::Equals": [{"Ref": f"LogGroupPrefix{n}"}, ""]}]}


def test_extra_prefixes_are_optional_patterns_ending_in_star(t):
    # LogGroupPrefix alone works as in 0.5.1, but has no default since 0.7.0.
    assert "Default" not in t["Parameters"]["LogGroupPrefix"]
    for n in (2, 3, 4):
        p = t["Parameters"][f"LogGroupPrefix{n}"]
        assert p["Default"] == ""
        rx = re.compile(p["AllowedPattern"])
        assert rx.fullmatch("") and rx.fullmatch("/aws/lambda/staging-*") and rx.fullmatch("/ecs/staging/*")
        assert not rx.fullmatch("/ecs/staging/api") and not rx.fullmatch("a,b*") and not rx.fullmatch("a* b*")


def test_extra_prefixes_refuse_a_wildcard_first_prefix(t):
    rule = t["Rules"]["ExtraLogGroupPrefixesNeedANarrowFirst"]
    assert rule["RuleCondition"] == {"Fn::Or": [
        {"Fn::Not": [{"Fn::Equals": [{"Ref": f"LogGroupPrefix{n}"}, ""]}]} for n in (2, 3, 4)]}
    assert rule["Assertions"][0]["Assert"] == {"Fn::Not": [{"Fn::Equals": [{"Ref": "LogGroupPrefix"}, "*"]}]}


def test_every_parameter_is_in_a_group(t):
    grouped = {p for g in t["Metadata"]["AWS::CloudFormation::Interface"]["ParameterGroups"] for p in g["Parameters"]}
    assert grouped == set(t["Parameters"])


def test_outputs(t):
    assert t["Outputs"]["RoleArn"]["Value"] == {"Fn::GetAtt": ["ReadRole", "Arn"]}


@pytest.mark.parametrize("bind,env,sub,op", [
    ("false", "", "repo:example-org/example-app:ref:refs/heads/main", "StringEquals"),
    ("false", "prod", "repo:example-org/example-app:environment:prod", "StringEquals"),
    ("true", "", "repo:example-org/example-app:ref:refs/heads/main:job_workflow_ref:"
                 "dawnfix/dawnfix/.github/workflows/dawnfix.yml@*", "StringLike"),
    ("true", "prod", "repo:example-org/example-app:environment:prod:job_workflow_ref:"
                     "dawnfix/dawnfix/.github/workflows/dawnfix.yml@*", "StringLike"),
])
def test_rendered_trust_binds_the_workflow_only_when_asked(bind, env, sub, op):
    """L3: BindWorkflow=true limits the role to the reusable Dawnfix workflow (job_workflow_ref in
    the repository's customised OIDC sub); the rendered trust passes verify_readonly either way."""
    import verify_readonly as vr
    _, trust = cfn_yaml.deployed(TEMPLATE, "ReadRole", BindWorkflow=bind, Environment=env)
    (st,) = trust["Statement"]
    cond = st["Condition"]
    assert cond[op]["token.actions.githubusercontent.com:sub"] == sub
    other = "StringLike" if op == "StringEquals" else "StringEquals"
    assert "token.actions.githubusercontent.com:sub" not in cond.get(other, {})
    p = vr.DEFAULT_PROFILE
    assert vr.trust_problems(trust, oidc_sub=p.oidc_sub, oidc_sub_form=p.oidc_sub_form,
                             other_oidc=p.other_oidc, oidc_sub_like=p.oidc_sub_like) == []


@pytest.mark.parametrize("name", ["dawnfix-read-role.yaml", "dawnfix-read-role-gitlab.yaml", "dawnfix-read-role-bitbucket.yaml"])
def test_log_group_prefix_is_required_in_every_read_role(name):
    """L3: no template implies "*" (every log group in the account)."""
    p = cfn_yaml.load(TEMPLATE.parent / name)["Parameters"]["LogGroupPrefix"]
    assert "Default" not in p
