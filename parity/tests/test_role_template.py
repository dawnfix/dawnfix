"""parity/iam/parity-role.yaml: the JSON policy and trust as one stack, with SubjectPrefix."""
import json
import re
from pathlib import Path

import pytest
import yaml

IAM = Path(__file__).resolve().parent.parent / "iam"


class _Cfn(yaml.SafeLoader):
    """YAML loader for CloudFormation short-form tags (!Ref, !Sub, !If, ...): long form as data."""


def _tag(name):
    key = "Ref" if name == "Ref" else f"Fn::{name}"

    def construct(loader, node):
        if isinstance(node, yaml.ScalarNode):
            value = loader.construct_scalar(node)
            return {key: value.split(".", 1) if name == "GetAtt" else value}
        if isinstance(node, yaml.SequenceNode):
            return {key: loader.construct_sequence(node, deep=True)}
        return {key: loader.construct_mapping(node, deep=True)}
    return construct


for _n in ("Ref", "Sub", "If", "Equals", "Not", "GetAtt", "And", "Or"):
    _Cfn.add_constructor(f"!{_n}", _tag(_n))


@pytest.fixture(scope="module")
def t():
    return yaml.load((IAM / "parity-role.yaml").read_text(), Loader=_Cfn)  # noqa: S506 - SafeLoader subclass


REPO = {"Repo": {"Fn::If": ["HasSubjectPrefix", {"Ref": "SubjectPrefix"},
                            {"Fn::Sub": "repo:${GitHubOrg}/${GitHubRepo}"}]}}


def test_subject_prefix_accepts_the_immutable_form_only(t):
    rx = re.compile(t["Parameters"]["SubjectPrefix"]["AllowedPattern"])
    assert t["Parameters"]["SubjectPrefix"]["Default"] == ""
    assert rx.fullmatch("") and rx.fullmatch("repo:example-org@12345678/my-app@987654321")
    for bad in ("repo:example-org/my-app", "repo:*@1/x@2", "repo:a@1/b@2:ref:refs/heads/main", "repo:a@1/*"):
        assert not rx.fullmatch(bad), bad
    assert t["Conditions"]["HasSubjectPrefix"] == {"Fn::Not": [{"Fn::Equals": [{"Ref": "SubjectPrefix"}, ""]}]}


def _statements(t, lambda_env=True, ecs_env=True):
    """The policy as deployed: each Fn::If [ReadsLambda|ReadsEcs, statement, AWS::NoValue] decided."""
    on = {"ReadsLambda": lambda_env, "ReadsEcs": ecs_env}
    (pol,) = t["Resources"]["ParityRole"]["Properties"]["Policies"]
    out = []
    for st in pol["PolicyDocument"]["Statement"]:
        if set(st) == {"Fn::If"}:
            cond, yes, no = st["Fn::If"]
            assert no == {"Ref": "AWS::NoValue"}
            st = yes if on[cond] else None
        if st is not None:
            out.append(st)
    return {**pol["PolicyDocument"], "Statement": out}


def test_the_policy_is_the_json_policy_word_for_word(t):
    # With the defaults (IncludeLambdaEnv and IncludeEcsEnv true).
    assert _statements(t) == json.loads((IAM / "parity-read-only-policy.json").read_text())


def test_env_value_sources_can_be_left_out(t):
    for name in ("IncludeLambdaEnv", "IncludeEcsEnv"):
        assert t["Parameters"][name]["Default"] == "true"
        assert t["Parameters"][name]["AllowedValues"] == ["true", "false"]
    assert t["Conditions"]["ReadsLambda"] == {"Fn::Equals": [{"Ref": "IncludeLambdaEnv"}, "true"]}
    assert t["Conditions"]["ReadsEcs"] == {"Fn::Equals": [{"Ref": "IncludeEcsEnv"}, "true"]}

    def actions(**kw):
        return {a for st in _statements(t, **kw)["Statement"] for a in st["Action"]}

    assert "lambda:ListFunctions" not in actions(lambda_env=False)
    assert not {a for a in actions(ecs_env=False) if a.startswith("ecs:")}
    assert actions(lambda_env=False, ecs_env=False) == {
        "ssm:DescribeParameters", "secretsmanager:ListSecrets", "secretsmanager:DescribeSecret",
        "sts:GetCallerIdentity", "cloudtrail:LookupEvents"}


def test_trust_is_the_json_trust_with_a_subject_prefix(t):
    trust = json.loads((IAM / "github-oidc-trust-policy.json").read_text())["Statement"][0]
    (st,) = t["Resources"]["ParityRole"]["Properties"]["AssumeRolePolicyDocument"]["Statement"]
    assert st["Sid"] == trust["Sid"] and st["Action"] == trust["Action"]
    assert st["Principal"]["Federated"] == {"Fn::If": ["CreateProvider", {"Ref": "GitHubOIDCProvider"},
                                                      {"Ref": "ExistingOIDCProviderArn"}]}
    assert set(st["Condition"]) == {"StringEquals"}  # exact match, no StringLike
    eq = st["Condition"]["StringEquals"]
    assert eq["token.actions.githubusercontent.com:aud"] == "sts.amazonaws.com"
    assert eq["token.actions.githubusercontent.com:sub"] == {"Fn::If": [
        "HasEnvironment",
        {"Fn::Sub": ["${Repo}:environment:${Environment}", REPO]},
        {"Fn::Sub": ["${Repo}:ref:refs/heads/${Branch}", REPO]}]}
    assert t["Parameters"]["Branch"]["Default"] == "main"
    # The JSON file is the default subject: repo:OWNER/REPO and the same branch.
    assert trust["Condition"]["StringEquals"]["token.actions.githubusercontent.com:sub"] == "repo:OWNER/REPO:ref:refs/heads/main"
