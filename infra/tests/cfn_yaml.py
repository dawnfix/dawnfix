"""YAML loader that understands CloudFormation short-form tags (!Ref, !Sub, !If, ...).

Each tag becomes its long form ({"Ref": x}, {"Fn::Sub": x}, ...), so a template can be
inspected as plain data without cfn-lint.
"""
import re

import yaml

_FN = ("And", "Base64", "Cidr", "Equals", "FindInMap", "GetAZs", "If", "ImportValue",
       "Join", "Not", "Or", "Select", "Split", "Sub", "Transform", "Length", "ToJsonString")


class CfnLoader(yaml.SafeLoader):
    pass


def _make(name):
    key = "Ref" if name == "Ref" else ("Condition" if name == "Condition" else f"Fn::{name}")

    def construct(loader, node):
        if isinstance(node, yaml.ScalarNode):
            value = loader.construct_scalar(node)
            if name == "GetAtt" and isinstance(value, str):
                value = value.split(".", 1)
        elif isinstance(node, yaml.SequenceNode):
            value = loader.construct_sequence(node, deep=True)
        else:
            value = loader.construct_mapping(node, deep=True)
        return {key: value}
    return construct


for _n in _FN + ("Ref", "GetAtt", "Condition"):
    CfnLoader.add_constructor(f"!{_n}", _make(_n))


def load(path):
    with open(path) as f:
        return yaml.load(f, Loader=CfnLoader)  # noqa: S506 - SafeLoader subclass


# Rendering: just enough CloudFormation to see the policy and trust a stack deploys.

NO_VALUE = object()
ACCOUNT = "123456789012"
PROVIDER = f"arn:aws:iam::{ACCOUNT}:oidc-provider/token.actions.githubusercontent.com"
_PSEUDO = {"AWS::Partition": "aws", "AWS::AccountId": ACCOUNT, "AWS::Region": "us-east-1", "AWS::NoValue": NO_VALUE}


def resolve(node, params, conditions):
    """Ref, Fn::If, Fn::Sub, Fn::Equals, Fn::Not, Fn::Or; AWS::NoValue drops the entry."""
    if isinstance(node, list):
        return [x for x in (resolve(x, params, conditions) for x in node) if x is not NO_VALUE]
    if not isinstance(node, dict):
        return node
    if set(node) == {"Ref"}:
        name = node["Ref"]
        if name in _PSEUDO:
            return _PSEUDO[name]
        return params.get(name, PROVIDER if name.endswith("OIDCProvider") else None)
    if set(node) == {"Fn::If"}:
        cond, yes, no = node["Fn::If"]
        return resolve(yes if conditions[cond] else no, params, conditions)
    if set(node) == {"Fn::Equals"}:
        a, b = resolve(node["Fn::Equals"], params, conditions)
        return a == b
    if set(node) == {"Fn::Not"}:
        return not resolve(node["Fn::Not"][0], params, conditions)
    if set(node) == {"Fn::Or"}:
        return any(resolve(node["Fn::Or"], params, conditions))
    if set(node) == {"Fn::Sub"}:
        spec = node["Fn::Sub"]
        text, local = (spec, {}) if isinstance(spec, str) else (spec[0], resolve(spec[1], params, conditions))
        values = {**{k: v for k, v in _PSEUDO.items() if v is not NO_VALUE}, **params, **local}
        return re.sub(r"\$\{([A-Za-z0-9:]+)\}", lambda m: str(values[m.group(1)]), text)
    out = {}
    for k, v in node.items():
        r = resolve(v, params, conditions)
        if r is not NO_VALUE:
            out[k] = r
    return out


def deployed(template, resource, **overrides):
    """(inline policies, trust) of the role `template` deploys with these parameters."""
    t = load(template)
    params = {k: str(v.get("Default", "")) for k, v in t["Parameters"].items()}
    params.update(GitHubOrg="example-org", GitHubRepo="example-app")
    if "LogGroupPrefix" in t["Parameters"] and "LogGroupPrefix" not in overrides:
        params["LogGroupPrefix"] = "/ecs/example-app/*"  # required since 0.7.0 (no default)
    params.update({k: str(v) for k, v in overrides.items()})
    conditions = {}
    for name, expr in t["Conditions"].items():
        conditions[name] = resolve(expr, params, conditions)
    props = t["Resources"][resource]["Properties"]
    inline = {p["PolicyName"]: resolve(p["PolicyDocument"], params, conditions) for p in props["Policies"]}
    return inline, resolve(props["AssumeRolePolicyDocument"], params, conditions)
