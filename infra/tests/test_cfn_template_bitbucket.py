"""Structural checks on infra/aws/dawnfix-read-role-bitbucket.yaml: the Bitbucket OIDC trust is
one deployment environment of one repository of one workspace, exactly (never the whole
repository, since 0.6.1); the
permissions are the GitHub role's read set, unchanged."""
import json
import re
from pathlib import Path

import pytest

import cfn_yaml
import verify_readonly as vr

ROOT = Path(__file__).resolve().parents[1] / "aws"
ISSUER = "api.bitbucket.org/2.0/workspaces/${Workspace}/pipelines-config/identity/oidc"


@pytest.fixture(scope="module")
def t():
    return cfn_yaml.load(ROOT / "dawnfix-read-role-bitbucket.yaml")


def test_trust_is_one_repository_with_the_workspace_audience(t):
    text, vars_ = t["Resources"]["ReadRole"]["Properties"]["AssumeRolePolicyDocument"]["Fn::Sub"]
    doc = json.loads(text)
    (st,) = doc["Statement"]
    assert st["Action"] == "sts:AssumeRoleWithWebIdentity" and set(st["Condition"]) == {"StringEquals", "StringLike"}
    assert st["Condition"]["StringEquals"] == {f"{ISSUER}:aud": "ari:cloud:bitbucket::workspace/${WorkspaceUuid}"}
    assert st["Condition"]["StringLike"] == {f"{ISSUER}:sub": "${SubPattern}"}
    assert st["Principal"]["Federated"] == "${ProviderArn}"
    assert vars_["SubPattern"] == {"Fn::Sub": "${RepositoryUuid}:${EnvironmentUuid}:*"}
    assert "AnyEnvironment" not in t["Conditions"] and "Default" not in t["Parameters"]["EnvironmentUuid"]
    assert vars_["ProviderArn"] == {"Fn::If": ["CreateProvider", {"Ref": "BitbucketOIDCProvider"},
                                               {"Ref": "ExistingOIDCProviderArn"}]}
    p = t["Resources"]["BitbucketOIDCProvider"]["Properties"]
    assert p["Url"] == {"Fn::Sub": f"https://{ISSUER}"}
    assert p["ClientIdList"] == [{"Fn::Sub": "ari:cloud:bitbucket::workspace/${WorkspaceUuid}"}]
    assert p["ThumbprintList"] == ["a031c46782e6e6c662c2c87c76da9aa62ccabd8e"]


def test_uuid_patterns(t):
    u = "555a99ae-b049-46d1-b165-1eec249d1d8c"
    ws = re.compile(t["Parameters"]["WorkspaceUuid"]["AllowedPattern"])
    repo = re.compile(t["Parameters"]["RepositoryUuid"]["AllowedPattern"])
    env = re.compile(t["Parameters"]["EnvironmentUuid"]["AllowedPattern"])
    assert ws.fullmatch(u) and not ws.fullmatch("{" + u + "}")
    assert repo.fullmatch("{" + u + "}") and not repo.fullmatch(u) and not repo.fullmatch("{*}")
    assert not env.fullmatch("") and env.fullmatch("{" + u + "}") and not env.fullmatch("*")
    assert re.compile(t["Parameters"]["Workspace"]["AllowedPattern"]).fullmatch("squalus")


def test_the_same_read_only_policy_as_the_github_role(t):
    gh = cfn_yaml.load(ROOT / "dawnfix-read-role.yaml")
    assert t["Resources"]["ReadRole"]["Properties"]["Policies"] == gh["Resources"]["ReadRole"]["Properties"]["Policies"]
    (pol,) = t["Resources"]["ReadRole"]["Properties"]["Policies"]
    assert vr.extra_grants([("template", {"Statement": pol["PolicyDocument"]["Statement"]})]) == []
    assert t["Outputs"]["RoleArn"]["Value"] == {"Fn::GetAtt": ["ReadRole", "Arn"]}


def _main_trust(sub, op="StringLike"):
    issuer = "api.bitbucket.org/2.0/workspaces/acme/pipelines-config/identity/oidc"
    return {"Version": "2012-10-17", "Statement": [{
        "Effect": "Allow", "Action": "sts:AssumeRoleWithWebIdentity",
        "Principal": {"Federated": f"arn:aws:iam::123456789012:oidc-provider/{issuer}"},
        "Condition": {"StringEquals": {f"{issuer}:aud": "ari:cloud:bitbucket::workspace/555a99ae-b049-46d1-b165-1eec249d1d8c"},
                      op: {f"{issuer}:sub": sub}}}]}


REPO = "{555a99ae-b049-46d1-b165-1eec249d1d8c}"
ENV = "{9d0b1c2e-3f4a-4b5c-8d6e-7f8091a2b3c4}"


def test_verify_readonly_holds_the_dawnfix_role_to_one_environment():
    # The dawnfix profile (the main loop's role) too: the repository-wide subject is refused.
    assert vr.trust_problems(_main_trust(f"{REPO}:{ENV}:*")) == []
    (p,) = vr.trust_problems(_main_trust(f"{REPO}:*"))
    assert "never the whole repository" in p
    assert vr.trust_problems(_main_trust("*"))
    assert vr.trust_problems(_main_trust(f"{REPO}:{ENV}:*", op="StringEquals"))


def test_verify_readonly_holds_the_dawnfix_gitlab_role_to_one_project_and_branch():
    def trust(sub, op="StringEquals"):
        return {"Statement": [{"Effect": "Allow", "Action": "sts:AssumeRoleWithWebIdentity",
                               "Principal": {"Federated": "arn:aws:iam::123456789012:oidc-provider/gitlab.com"},
                               "Condition": {"StringEquals": {"gitlab.com:aud": "https://gitlab.com"}, **({op: {"gitlab.com:sub": sub}} if op != "StringEquals" else {})}}]}
    good = trust("x")
    good["Statement"][0]["Condition"]["StringEquals"]["gitlab.com:sub"] = "project_path:acme/shop-api:ref_type:branch:ref:main"
    assert vr.trust_problems(good) == []
    for bad in ("project_path:acme/*:ref_type:branch:ref:main", "project_path:acme/shop-api:ref_type:branch:ref:*"):
        b = trust("x")
        b["Statement"][0]["Condition"]["StringEquals"]["gitlab.com:sub"] = bad
        assert vr.trust_problems(b), bad
    assert vr.trust_problems(trust("project_path:acme/shop-api:*", op="StringLike"))


def test_the_rendered_role_passes_verify(capsys):
    inline, trust = cfn_yaml.deployed(ROOT / "dawnfix-read-role-bitbucket.yaml", "ReadRole", Workspace="acme",
                                      WorkspaceUuid="555a99ae-b049-46d1-b165-1eec249d1d8c", RepositoryUuid=REPO,
                                      EnvironmentUuid=ENV, CreateOIDCProvider="false",
                                      ExistingOIDCProviderArn="arn:aws:iam::123456789012:oidc-provider/api.bitbucket.org/2.0/workspaces/acme/pipelines-config/identity/oidc")
    doc = json.loads(trust)
    assert vr.trust_problems(doc) == []
    assert doc["Statement"][0]["Condition"]["StringLike"] == {
        "api.bitbucket.org/2.0/workspaces/acme/pipelines-config/identity/oidc:sub": f"{REPO}:{ENV}:*"}
