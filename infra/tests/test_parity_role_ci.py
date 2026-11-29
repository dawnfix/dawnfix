"""parity/iam/parity-role-gitlab.yaml and parity-role-bitbucket.yaml: the Parity role for the GitLab
and Bitbucket templates. The policy is parity-role.yaml's (GitHub), word for word, opt-outs
included; the trust is the GitLab or Bitbucket form of Dawnfix's own read roles; and
verify_readonly.py --profile parity passes them, rendered as deployed, and refuses loose trusts."""
import json
import re
from pathlib import Path

import pytest

import cfn_yaml
import verify_readonly as vr
from test_verify_readonly_rendered import PARITY_ROLE, PolicyIam

ROOT = Path(__file__).resolve().parents[2]
IAM = ROOT / "parity" / "iam"
GITHUB = IAM / "parity-role.yaml"
GITLAB = IAM / "parity-role-gitlab.yaml"
BITBUCKET = IAM / "parity-role-bitbucket.yaml"
ACCOUNT = "123456789012"
GL_PROVIDER = f"arn:aws:iam::{ACCOUNT}:oidc-provider/gitlab.com"
BB_ISSUER = "api.bitbucket.org/2.0/workspaces/acme/pipelines-config/identity/oidc"
BB_PROVIDER = f"arn:aws:iam::{ACCOUNT}:oidc-provider/{BB_ISSUER}"
WS = "0b9f4c1e-3a1d-4c55-9b0e-2f6d8a7c1e44"
REPO = "{7d2e1f90-5c3b-4a8e-9d61-0c4b2a9e8f13}"
ENV = "{c1a5e7b2-9f04-4d3c-8e6a-5b2d7f1c0a98}"


def render(template, provider, **params):
    inline, trust = cfn_yaml.deployed(template, "ParityRole", ExistingOIDCProviderArn=provider,
                                      CreateOIDCProvider="false", **params)
    return inline, (json.loads(trust) if isinstance(trust, str) else trust)


def gitlab_role(**params):
    return render(GITLAB, GL_PROVIDER, ProjectPath="acme/platform/infrastructure", **params)


def bitbucket_role(**params):
    params.setdefault("EnvironmentUuid", ENV)
    return render(BITBUCKET, BB_PROVIDER, Workspace="acme", WorkspaceUuid=WS, RepositoryUuid=REPO, **params)


ON = {"IncludeLambdaEnv": "true", "IncludeEcsEnv": "true"}


@pytest.mark.parametrize("params", [ON, {**ON, "IncludeLambdaEnv": "false"}, {**ON, "IncludeEcsEnv": "false"},
                                    {"IncludeLambdaEnv": "false", "IncludeEcsEnv": "false"}])
def test_the_policy_is_the_github_roles_word_for_word(params):
    gh, _ = cfn_yaml.deployed(GITHUB, "ParityRole", **params)
    assert gitlab_role(**params)[0] == gh
    assert bitbucket_role(**params)[0] == gh


def test_the_env_value_reads_are_off_by_default():
    # Secure by default on GitLab and Bitbucket: no lambda:ListFunctions, no ECS reads, unless asked for.
    for t in (GITLAB, BITBUCKET):
        p = cfn_yaml.load(t)["Parameters"]
        assert p["IncludeLambdaEnv"]["Default"] == "false" and p["IncludeEcsEnv"]["Default"] == "false"
    for inline, _ in (gitlab_role(), bitbucket_role()):
        acts = {a for st in inline["dawnfix-parity-read-only"]["Statement"] for a in st["Action"]}
        assert not acts & {"lambda:ListFunctions", "ecs:DescribeTaskDefinition", "ecs:ListServices", "ecs:DescribeServices"}
    for t in (GITLAB, BITBUCKET):
        assert cfn_yaml.load(t)["Resources"]["ParityRole"]["Properties"]["Policies"] == \
            cfn_yaml.load(GITHUB)["Resources"]["ParityRole"]["Properties"]["Policies"]


def test_gitlab_trust_is_one_project_on_one_branch():
    _, trust = gitlab_role(Branch="main")
    (st,) = trust["Statement"]
    assert st["Principal"] == {"Federated": GL_PROVIDER} and set(st["Condition"]) == {"StringEquals"}
    assert st["Condition"]["StringEquals"] == {
        "gitlab.com:aud": "https://gitlab.com",
        "gitlab.com:sub": "project_path:acme/platform/infrastructure:ref_type:branch:ref:main"}
    t = cfn_yaml.load(GITLAB)
    assert t["Parameters"]["GitLabUrl"]["AllowedValues"] == ["https://gitlab.com"]
    assert t["Parameters"]["RoleName"]["Default"] == "dawnfix-parity"


def test_bitbucket_trust_is_one_deployment_environment_only():
    _, trust = bitbucket_role()
    (st,) = trust["Statement"]
    assert st["Principal"] == {"Federated": BB_PROVIDER}
    assert st["Condition"] == {"StringEquals": {f"{BB_ISSUER}:aud": f"ari:cloud:bitbucket::workspace/{WS}"},
                               "StringLike": {f"{BB_ISSUER}:sub": f"{REPO}:{ENV}:*"}}
    # Required, a UUID: no default and no repository-wide fallback (any branch or PR pipeline).
    p = cfn_yaml.load(BITBUCKET)["Parameters"]["EnvironmentUuid"]
    assert "Default" not in p and not re.fullmatch(p["AllowedPattern"], "") and re.fullmatch(p["AllowedPattern"], ENV)
    assert "AnyEnvironment" not in cfn_yaml.load(BITBUCKET)["Conditions"]
    assert "Deployment permissions" in BITBUCKET.read_text()


def test_gitlab_trust_pins_project_and_branch_exactly():
    p = cfn_yaml.load(GITLAB)["Parameters"]
    for bad in ("*", "main*", "feature/*"):
        assert not re.fullmatch(p["Branch"]["AllowedPattern"], bad)
    assert not re.fullmatch(p["ProjectPath"]["AllowedPattern"], "acme/*")


def run(iam, *args, capsys):
    rc = vr.main([iam.role_arn, "--json", "--profile", "parity", *args], iam=iam)
    return rc, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("make, params, flags", [
    (gitlab_role, {}, ["--no-lambda-env", "--no-ecs-env"]), (gitlab_role, ON, []),
    (gitlab_role, {"IncludeEcsEnv": "true"}, ["--no-lambda-env"]),
    (bitbucket_role, {}, ["--no-lambda-env", "--no-ecs-env"]), (bitbucket_role, ON, []),
])
def test_verify_readonly_passes_the_rendered_roles(make, params, flags, capsys):
    inline, trust = make(**params)
    rc, out = run(PolicyIam(PARITY_ROLE, inline, trust), *flags, capsys=capsys)
    assert rc == 0 and out["ok"], out


def test_verify_readonly_refuses_the_default_roles_without_the_opt_out_flags(capsys):
    inline, trust = gitlab_role()
    rc, out = run(PolicyIam(PARITY_ROLE, inline, trust), capsys=capsys)
    assert rc == 1 and any("--no-lambda-env" in d for d in out["denied_required"])


def test_expect_sub_works_for_gitlab_and_bitbucket(capsys):
    inline, trust = gitlab_role(**ON)
    rc, _ = run(PolicyIam(PARITY_ROLE, inline, trust), "--expect-sub",
                "project_path:acme/platform/infrastructure:ref_type:branch:ref:main", capsys=capsys)
    assert rc == 0
    rc, out = run(PolicyIam(PARITY_ROLE, inline, trust), "--expect-sub",
                  "project_path:acme/other:ref_type:branch:ref:main", capsys=capsys)
    assert rc == 1 and "is not the expected" in out["trust_problems"][0]
    inline, trust = bitbucket_role(**ON)
    rc, _ = run(PolicyIam(PARITY_ROLE, inline, trust), "--expect-sub", f"{REPO}:{ENV}:*", capsys=capsys)
    assert rc == 0


def loosen(trust, fn):
    t = json.loads(json.dumps(trust))
    fn(t["Statement"][0]["Condition"])
    return t


@pytest.mark.parametrize("make, change, says", [
    (gitlab_role, lambda c: c["StringEquals"].update({"gitlab.com:sub": "project_path:acme/*:ref_type:branch:ref:main"}), "exact form"),
    (gitlab_role, lambda c: c.update({"StringLike": {"gitlab.com:sub": c["StringEquals"].pop("gitlab.com:sub")}}), "exact form"),
    (gitlab_role, lambda c: c["StringEquals"].pop("gitlab.com:sub"), "without a sub condition"),
    (gitlab_role, lambda c: c["StringEquals"].pop("gitlab.com:aud"), "without an aud condition"),
    (bitbucket_role, lambda c: c["StringLike"].update({f"{BB_ISSUER}:sub": "*"}), "exact form"),
    # The repository-wide form: any pipeline of the repository, a pull request's included.
    (bitbucket_role, lambda c: c["StringLike"].update({f"{BB_ISSUER}:sub": f"{REPO}:*"}), "never the whole repository"),
    (bitbucket_role, lambda c: c["StringEquals"].update({f"{BB_ISSUER}:aud": "*"}), "one workspace's audience"),
    (bitbucket_role, lambda c: c.pop("StringLike"), "without a sub condition"),
])
def test_verify_readonly_refuses_loose_ci_trusts(make, change, says, capsys):
    inline, trust = make(**ON)
    rc, out = run(PolicyIam(PARITY_ROLE, inline, loosen(trust, change)), capsys=capsys)
    assert rc == 1 and any(says in p for p in out["trust_problems"]), out


def test_other_issuers_are_still_refused_and_receipt_stays_github_only(capsys):
    inline, trust = gitlab_role(**ON)
    t = json.loads(json.dumps(trust))
    t["Statement"][0]["Principal"] = {"Federated": f"arn:aws:iam::{ACCOUNT}:oidc-provider/gitlab.example.com"}
    rc, out = run(PolicyIam(PARITY_ROLE, inline, t), capsys=capsys)
    assert rc == 1 and any("other than GitHub, GitLab or Bitbucket OIDC" in p for p in out["trust_problems"])
    assert vr.trust_problems(trust, oidc_sub=vr.RECEIPT_SUB, other_oidc=vr.ROLE_PROFILES["receipt"].other_oidc) \
        == [f"trust policy allows a principal other than GitHub OIDC: {json.dumps(trust['Statement'][0]['Principal'], sort_keys=True)}",
            "trust policy does not trust GitHub OIDC"]


def test_bitbucket_uuid_patterns_match_the_main_read_role():
    a = cfn_yaml.load(BITBUCKET)["Parameters"]
    b = cfn_yaml.load(ROOT / "infra" / "aws" / "dawnfix-read-role-bitbucket.yaml")["Parameters"]
    for k in ("Workspace", "WorkspaceUuid", "RepositoryUuid"):
        assert a[k]["AllowedPattern"] == b[k]["AllowedPattern"], k
    # Parity's is the main read role's, without its empty (repository-wide) choice.
    assert b["EnvironmentUuid"]["AllowedPattern"] == a["EnvironmentUuid"]["AllowedPattern"].replace("^\\{", "^(\\{").replace("}$", "})?$")
    assert re.fullmatch(a["RepositoryUuid"]["AllowedPattern"], REPO)
