"""verify_readonly --profile parity / receipt: the Parity metadata role
(parity/iam/parity-role.yaml) and the Receipt Cost Explorer role (receipt/iam/receipt-role.yaml),
against stubbed IAM. The role a template deploys passes; any action beyond what it grants, any
value read (ssm:GetParameter*, secretsmanager:GetSecretValue, kms:Decrypt, ...), any write, and
a trust whose sub is not the template's form is refused. No network, no credentials."""
import json
import re
from pathlib import Path

import pytest

import cfn_yaml
import verify_readonly as vr
from test_verify_readonly import FakeIam

ROOT = Path(__file__).resolve().parents[2]
PARITY_TEMPLATE = ROOT / "parity" / "iam" / "parity-role.yaml"
RECEIPT_TEMPLATE = ROOT / "receipt" / "iam" / "receipt-role.yaml"
PARITY = vr.ROLE_PROFILES["parity"]
RECEIPT = vr.ROLE_PROFILES["receipt"]
PARITY_ROLE = "arn:aws:iam::123456789012:role/dawnfix-parity"
RECEIPT_ROLE = "arn:aws:iam::123456789012:role/dawnfix-receipt"
PROVIDER = "arn:aws:iam::123456789012:oidc-provider/token.actions.githubusercontent.com"
IMMUTABLE = "repo:example-org@1234567/example-app@987654321"


def resolve(node, params, conditions):
    """Just enough of CloudFormation to render a trust: Ref, Fn::If, Fn::Sub, Fn::Equals, Fn::Not."""
    if isinstance(node, list):
        return [resolve(x, params, conditions) for x in node]
    if not isinstance(node, dict):
        return node
    if set(node) == {"Ref"}:
        return params.get(node["Ref"], PROVIDER if node["Ref"] == "GitHubOIDCProvider" else None)
    if set(node) == {"Fn::If"}:
        cond, yes, no = node["Fn::If"]
        return resolve(yes if conditions[cond] else no, params, conditions)
    if set(node) == {"Fn::Equals"}:
        a, b = resolve(node["Fn::Equals"], params, conditions)
        return a == b
    if set(node) == {"Fn::Not"}:
        return not resolve(node["Fn::Not"][0], params, conditions)
    if set(node) == {"Fn::Sub"}:
        spec = node["Fn::Sub"]
        text, local = (spec, {}) if isinstance(spec, str) else (spec[0], resolve(spec[1], params, conditions))
        return re.sub(r"\$\{([A-Za-z0-9]+)\}", lambda m: str({**params, **local}[m.group(1)]), text)
    return {k: resolve(v, params, conditions) for k, v in node.items()}


def deployed(template, resource, **overrides):
    """(inline policies, trust) of the role the template deploys with these parameters."""
    t = cfn_yaml.load(template)
    params = {k: str(v.get("Default", "")) for k, v in t["Parameters"].items()}
    params.update(GitHubOrg="example-org", GitHubRepo="example-app", **overrides)
    conditions = {}
    for name, expr in t["Conditions"].items():
        conditions[name] = resolve(expr, params, conditions)
    props = t["Resources"][resource]["Properties"]
    inline = {p["PolicyName"]: p["PolicyDocument"] for p in props["Policies"]}
    return inline, resolve(props["AssumeRolePolicyDocument"], params, conditions)


def granted(inline):
    return {a for doc in inline.values() for st in doc["Statement"] if st["Effect"] == "Allow"
            for a in vr._as_list(st["Action"])}


def parity(template_params=None, **kw):
    inline, trust = deployed(PARITY_TEMPLATE, "ParityRole", **(template_params or {}))
    kw.setdefault("inline", inline)
    kw.setdefault("trust", trust)
    return FakeIam(profile=PARITY, role=PARITY_ROLE, **kw)


def receipt(template_params=None, **kw):
    inline, trust = deployed(RECEIPT_TEMPLATE, "ReceiptRole", **(template_params or {}))
    kw.setdefault("inline", inline)
    kw.setdefault("trust", trust)
    return FakeIam(profile=RECEIPT, role=RECEIPT_ROLE, **kw)


def test_the_profiles_allow_exactly_what_the_templates_grant():
    assert set(PARITY.required) | set(PARITY.expected) == granted(deployed(PARITY_TEMPLATE, "ParityRole")[0])
    assert set(RECEIPT.required) | set(RECEIPT.expected) == granted(deployed(RECEIPT_TEMPLATE, "ReceiptRole")[0])
    for p in (PARITY, RECEIPT):
        assert not (set(p.required) | set(p.expected)) & set(p.writes)
        assert len(set(p.writes)) == len(p.writes)
        for a in ("ssm:GetParameter", "ssm:GetParameters", "ssm:GetParametersByPath", "secretsmanager:GetSecretValue",
                  "kms:Decrypt", "lambda:GetFunctionConfiguration"):
            assert a in p.writes, (p.name, a)


@pytest.mark.parametrize("template_params,sub", [
    ({}, "repo:example-org/example-app:ref:refs/heads/main"),
    ({"Environment": "dawnfix-parity"}, "repo:example-org/example-app:environment:dawnfix-parity"),
    ({"SubjectPrefix": IMMUTABLE}, f"{IMMUTABLE}:ref:refs/heads/main"),
    ({"SubjectPrefix": IMMUTABLE, "Environment": "qc"}, f"{IMMUTABLE}:environment:qc"),
])
def test_the_parity_template_role_passes(template_params, sub, capsys):
    f = parity(template_params)
    rc = vr.main([PARITY_ROLE, "--profile", "parity", "--expect-sub", sub], iam=f.client)
    f.done()
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "read-only, OK" in out


@pytest.mark.parametrize("template_params,sub", [
    ({}, "repo:example-org/example-app:environment:dawnfix-receipt"),
    ({"SubjectPrefix": IMMUTABLE}, f"{IMMUTABLE}:environment:dawnfix-receipt"),
])
def test_the_receipt_template_role_passes(template_params, sub, capsys):
    f = receipt(template_params)
    rc = vr.main([RECEIPT_ROLE, "--profile", "receipt", "--expect-sub", sub, "--json"], iam=f.client)
    f.done()
    out = json.loads(capsys.readouterr().out)
    assert rc == 0, out
    assert out["ok"] and not out["trust_problems"]


@pytest.mark.parametrize("value_read", ["ssm:GetParameter", "ssm:GetParametersByPath", "secretsmanager:GetSecretValue",
                                        "kms:Decrypt", "lambda:GetFunction", "ssm:PutParameter",
                                        "ecs:RegisterTaskDefinition", "cloudtrail:StopLogging"])
def test_parity_refuses_a_value_read_or_write_in_simulation(value_read):
    f = parity(allowed={value_read})
    report = vr.verify(f.client, PARITY_ROLE, profile=PARITY)
    f.done()
    assert not report.ok
    assert report.allowed_writes == [f"{value_read} on *"]


@pytest.mark.parametrize("extra", ["ssm:GetParameter*", "ssm:GetParameters", "secretsmanager:GetSecretValue",
                                   "kms:Decrypt", "ssm:Describe*", "ecs:*", "lambda:GetFunctionConfiguration", "*"])
def test_parity_refuses_any_grant_beyond_the_template(extra):
    inline, _ = deployed(PARITY_TEMPLATE, "ParityRole")
    (name,) = inline
    doc = {"Version": "2012-10-17", "Statement": inline[name]["Statement"] + [
        {"Effect": "Allow", "Action": extra, "Resource": "*"}]}
    f = parity(inline={name: doc})
    report = vr.verify(f.client, PARITY_ROLE, profile=PARITY)
    f.done()
    assert report.extra_grants == [f"inline:{name}: {extra}"]


def test_parity_without_cloudtrail_still_passes_but_says_so():
    f = parity(denied_reads={"cloudtrail:LookupEvents"})
    report = vr.verify(f.client, PARITY_ROLE, profile=PARITY)
    f.done()
    assert report.ok
    assert report.denied_expected == ["cloudtrail:LookupEvents on *"]


@pytest.mark.parametrize("extra", ["ce:Get*", "ce:GetCostAndUsageWithResources", "ssm:DescribeParameters",
                                   "secretsmanager:GetSecretValue", "kms:Decrypt"])
def test_receipt_refuses_any_grant_beyond_ce_get_cost_and_usage(extra):
    inline, _ = deployed(RECEIPT_TEMPLATE, "ReceiptRole")
    (name,) = inline
    doc = {"Version": "2012-10-17", "Statement": inline[name]["Statement"] + [
        {"Effect": "Allow", "Action": [extra], "Resource": "*"}]}
    f = receipt(inline={name: doc})
    report = vr.verify(f.client, RECEIPT_ROLE, profile=RECEIPT)
    f.done()
    assert report.extra_grants == [f"inline:{name}: {extra}"]


@pytest.mark.parametrize("value_read", ["ssm:GetParameters", "secretsmanager:GetSecretValue", "kms:Decrypt",
                                        "ce:CreateAnomalyMonitor", "logs:FilterLogEvents"])
def test_receipt_refuses_a_value_read_or_write_in_simulation(value_read):
    f = receipt(allowed={value_read})
    report = vr.verify(f.client, RECEIPT_ROLE, profile=RECEIPT)
    f.done()
    assert report.allowed_writes == [f"{value_read} on *"]


def _trust(sub, op="StringEquals", principal=None):
    return {"Version": "2012-10-17", "Statement": [{
        "Effect": "Allow",
        "Principal": principal or {"Federated": PROVIDER},
        "Action": "sts:AssumeRoleWithWebIdentity",
        "Condition": {op: {"token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
                           "token.actions.githubusercontent.com:sub": sub}},
    }]}


@pytest.mark.parametrize("sub,op,why", [
    # a branch is not the receipt's environment
    ("repo:example-org/example-app:ref:refs/heads/main", "StringEquals", "not the template's exact form"),
    ("repo:example-org/example-app:pull_request", "StringEquals", "not the template's exact form"),
    ("repo:example-org/example-app:environment:*", "StringLike", "not the template's exact form"),
    ("repo:example-org/*:environment:dawnfix-receipt", "StringLike", "not pinned to one repository"),
])
def test_receipt_trust_must_be_the_environment_form(sub, op, why):
    f = receipt(trust=_trust(sub, op))
    report = vr.verify(f.client, RECEIPT_ROLE, profile=RECEIPT)
    f.done()
    assert len(report.trust_problems) == 1 and why in report.trust_problems[0], report.trust_problems


@pytest.mark.parametrize("sub", ["repo:example-org/example-app:pull_request", "repo:example-org/example-app:ref:refs/tags/v1",
                                 "repo:example-org/example-app:ref:refs/heads/*"])
def test_parity_trust_must_be_a_branch_or_an_environment(sub):
    f = parity(trust=_trust(sub, "StringLike" if "*" in sub else "StringEquals"))
    report = vr.verify(f.client, PARITY_ROLE, profile=PARITY)
    f.done()
    assert len(report.trust_problems) == 1 and "not the template's exact form" in report.trust_problems[0]


def test_expect_sub_pins_the_repository(capsys):
    f = receipt()
    rc = vr.main([RECEIPT_ROLE, "--profile", "receipt", "--expect-sub",
                  "repo:other-org/other-app:environment:dawnfix-receipt", "--json"], iam=f.client)
    f.done()
    out = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert out["trust_problems"] == ["sub condition 'repo:example-org/example-app:environment:dawnfix-receipt' is not "
                                     "the expected 'repo:other-org/other-app:environment:dawnfix-receipt'"]


@pytest.mark.parametrize("principal", [{"AWS": "arn:aws:iam::210987654321:root"}, {"Service": "lambda.amazonaws.com"},
                                       {"Federated": "arn:aws:iam::123456789012:oidc-provider/gitlab.com"}])
def test_the_trust_is_github_oidc_only(principal):
    trust = _trust("repo:example-org/example-app:environment:dawnfix-receipt")
    trust["Statement"].append({"Effect": "Allow", "Principal": principal, "Action": "sts:AssumeRole"})
    for make, role, profile in ((receipt, RECEIPT_ROLE, RECEIPT), (parity, PARITY_ROLE, PARITY)):
        f = make(trust=trust)
        report = vr.verify(f.client, role, profile=profile)
        f.done()
        assert report.trust_problems == [
            "trust policy allows a principal other than GitHub OIDC: " + json.dumps(principal, sort_keys=True)]


def test_a_role_that_trusts_no_github_oidc_is_refused():
    trust = {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Principal": {"Service": "ecs-tasks.amazonaws.com"}, "Action": "sts:AssumeRole"}]}
    f = receipt(trust=trust)
    report = vr.verify(f.client, RECEIPT_ROLE, profile=RECEIPT)
    f.done()
    assert "trust policy does not trust GitHub OIDC" in report.trust_problems


def test_the_dawnfix_read_role_is_not_a_parity_role():
    """Its log and metric grants are outside the parity scope, and it lacks the metadata reads."""
    f = FakeIam(profile=PARITY, role=PARITY_ROLE, denied_reads=set(PARITY.required))
    report = vr.verify(f.client, PARITY_ROLE, profile=PARITY)
    f.done()
    assert not report.ok
    assert "ssm:DescribeParameters on *" in report.denied_required
    assert any("logs:FilterLogEvents" in g for g in report.extra_grants)


@pytest.mark.parametrize("prompt,profile,venv", [("parity-ci.md", "parity", "dawnfix-parity"),
                                                 ("receipt.md", "receipt", "dawnfix-receipt")])
def test_the_prompts_run_it_and_stop_if_it_fails(prompt, profile, venv):
    text = (ROOT / "prompts" / prompt).read_text()
    assert "infra/aws/verify_readonly.py" in text
    assert re.search(rf'"\$HOME/\.cache/{venv}/bin/python" verify_readonly\.py <RoleArn> --profile {profile} \\\n\s+--expect-sub repo:OWNER/REPO:', text)
    assert re.search(r"If it says REFUSED or exits 2, stop and show me its report", text)
    assert "Never widen" in text
