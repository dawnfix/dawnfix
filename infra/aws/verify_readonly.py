#!/usr/bin/env python3
"""Verify that a Dawnfix AWS role is read-only before the workflow is allowed to use it.

    python verify_readonly.py arn:aws:iam::123456789012:role/dawnfix-read \
        [--log-group /ecs/staging/api ...] [--outside-log-group /ecs/prod/api ...] \
        [--alarm-prefix staging- | --no-alarms] \
        [--region us-east-1] [--aws-profile admin] [--json]
    python verify_readonly.py arn:aws:iam::123456789012:role/fleet-read --profile fleet
    python verify_readonly.py arn:aws:iam::123456789012:role/dawnfix-parity --profile parity \
        [--expect-sub repo:ORG/REPO:ref:refs/heads/main] [--no-lambda-env] [--no-ecs-env]
    python verify_readonly.py arn:aws:iam::123456789012:role/dawnfix-receipt --profile receipt \
        [--expect-sub repo:ORG/REPO:environment:dawnfix-receipt]

`--profile` picks which role is being checked (default `dawnfix`, the error-log read role;
`fleet`, the agency board's per-client read role, whose required set is exactly what the
board's collector calls; `parity`, parity/iam/parity-role.yaml, metadata only and never a
value; `receipt`, receipt/iam/receipt-role.yaml, ce:GetCostAndUsage only). For `parity` and
`receipt` the role may grant exactly what its template grants, every value-reading action
(ssm:GetParameter*, secretsmanager:GetSecretValue, kms:Decrypt, lambda:GetFunction*, ...)
and every write must be denied, the trust must be GitHub OIDC only, and its sub must be the
template's form: repo:ORG/REPO or the immutable repo:ORG@ID/REPO@ID (SubjectPrefix), then
:ref:refs/heads/BRANCH or :environment:NAME for parity, :environment:NAME for receipt. Parity
also runs on GitLab CI and Bitbucket Pipelines, so its role may instead trust gitlab.com OIDC
(parity-role-gitlab.yaml: aud and an exact StringEquals sub
project_path:GROUP/PROJECT:ref_type:branch:ref:BRANCH) or one Bitbucket workspace's OIDC
(parity-role-bitbucket.yaml: aud ari:cloud:bitbucket::workspace/UUID and a StringLike sub
{REPO-UUID}:{ENV-UUID}:*, one deployment environment; the repository-wide {REPO-UUID}:* is
refused), and nothing else.
`--expect-sub` also requires that exact sub. `--no-lambda-env` / `--no-ecs-env` (parity): the
role was deployed with IncludeLambdaEnv=false / IncludeEcsEnv=false, so lambda:ListFunctions /
the ECS reads (DescribeTaskDefinition returns plain env values) must be DENIED instead of
required. The caller's AWS credentials profile is
`--aws-profile`; an older `--profile <aws profile>` that names no role profile is still taken
as that, with a note on stderr.

Run it with the customer's own (admin) credentials, not the role's. Three checks:

1. Simulation (iam:SimulatePrincipalPolicy, includes permission boundaries and SCPs):
   every write or secret-reading action in WRITE_ACTIONS must be denied, against "*" and
   against each given log group, and so must the Logs Insights reads in CROSS_SCOPE_READS
   (their results are not scoped to a log group); every action in REQUIRED_READ_ACTIONS (what
   dawnfix-core calls) must be allowed. With --outside-log-group (log groups of other
   environments in a shared account, production next to staging), the log reads must be DENIED on
   each of those: the role's log group patterns (LogGroupPrefix, LogGroupPrefix2-4) do not
   reach them. Alarms (dawnfix profile): with --alarm-prefix PREFIX (the role's AlarmNamePrefix),
   cloudwatch:DescribeAlarms must be allowed on arn:...:alarm:PREFIX* and DENIED on "*" and on
   an alarm outside it, and every Allow that grants it (cloudwatch:Describe*, cloudwatch:* too)
   may name exactly arn:<partition>:cloudwatch:<region or *>:<account>:alarm:PREFIX* and nothing
   else; with --no-alarms (ReadAlarms=false) it must be DENIED on "*", on every alarm prefix the
   policies name and on an arbitrary alarm, and no Allow may grant it; with neither, one scope
   ("*" or one alarm-name prefix found in the policies) is accepted and named (alarm_scope),
   and more than one (two prefixes, a prefix next to "*") is refused.
2. Policy scan: every Allow statement in the role's inline and attached policies may only
   grant actions inside READ_ONLY_PATTERNS, and no pattern that covers CROSS_SCOPE_READS.
   The simulator matches resources literally, so a
   grant such as s3:PutObject on one bucket would not show up against "*"; this catches it.
3. Trust policy: if GitHub OIDC is trusted, the statement must pin `aud` and `sub`. GitLab OIDC
   (gitlab.com) must pin `aud` and one exact StringEquals `sub`,
   project_path:GROUP/PROJECT:ref_type:branch:ref:BRANCH; Bitbucket OIDC must pin the workspace
   audience and a StringLike `sub` of ONE deployment environment, {REPO-UUID}:{ENV-UUID}:*
   (the repository-wide {REPO-UUID}:* is refused, since 0.6.1), for every role profile.

Exit 0 when the role passes, 1 when it does not, 2 on usage or AWS errors.
Caller needs iam:SimulatePrincipalPolicy, iam:GetRole, iam:ListRolePolicies,
iam:GetRolePolicy, iam:ListAttachedRolePolicies, iam:GetPolicy, iam:GetPolicyVersion.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import re
import sys
import urllib.parse
from dataclasses import dataclass, field, replace

ROLE_ARN = re.compile(r"^arn:(aws[a-z-]*):iam::(\d{12}):role/(?:[\w+=,.@-]+/)*([\w+=,.@-]+)$")
GITHUB_OIDC = "token.actions.githubusercontent.com"
GITLAB_OIDC = "gitlab.com"
# Bitbucket's issuer is per workspace: api.bitbucket.org/2.0/workspaces/<ws>/pipelines-config/identity/oidc.
BITBUCKET_OIDC = re.compile(r"^api\.bitbucket\.org/2\.0/workspaces/[A-Za-z0-9_.-]{1,100}/pipelines-config/identity/oidc$")
GITLAB_SUB = re.compile(r"^project_path:[A-Za-z0-9_.][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_.][A-Za-z0-9_.-]*){1,20}"
                        r":ref_type:branch:ref:[A-Za-z0-9_./-]{1,255}$")
_UUID = r"\{[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}"
# Repository AND deployment environment: a repository-wide {REPO}:* would let any pipeline of the
# repository (a branch's, a pull request's) assume the role.
BITBUCKET_SUB = re.compile(rf"^{_UUID}:{_UUID}:\*$")
BITBUCKET_AUD = re.compile(r"^ari:cloud:bitbucket::workspace/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

# What dawnfix-core actually calls (core/src/dawnfix_core/sources/aws.py). Must be allowed.
REQUIRED_READ_ACTIONS = (
    "logs:FilterLogEvents",
    "cloudwatch:DescribeAlarms",
    "cloudwatch:GetMetricData",
    "elasticloadbalancing:DescribeLoadBalancers",
    "elasticloadbalancing:DescribeTargetGroups",
)
# The rest of what infra/aws/dawnfix-read-role.yaml grants: nothing since 0.5.1, the template
# grants exactly REQUIRED_READ_ACTIONS. Reported if denied, not fatal.
EXPECTED_READ_ACTIONS: tuple[str, ...] = ()
# Log actions that are scoped to log groups by the template; simulated per log group.
LOG_GROUP_SCOPED = {"logs:FilterLogEvents"}
# Scoped to alarm names by the template's AlarmNamePrefix (arn:...:alarm:<prefix>*), or not
# granted at all with ReadAlarms=false. The simulator matches resources literally, so a
# prefix-scoped grant is implicitDeny on "*": it is simulated on an alarm ARN instead.
DESCRIBE_ALARMS = "cloudwatch:DescribeAlarms"
ALARM_ARN = re.compile(r"^arn:[a-z-]+:cloudwatch:[^:]*:[^:]*:alarm:(.*)$")
PROBE_ALARM = "dawnfix-verify-probe"
OUTSIDE_ALARM = "dawnfix-verify-outside-alarm-prefix"

# Reads that escape LogGroupPrefix. GetQueryResults takes no resource, so with DescribeQueries
# (or logs:Describe*) a role can list and read the results of ANY principal's Logs Insights
# queries in the account; GetLogRecord reads any event from a query's record pointer. Core
# calls none of them: a role that may is refused (simulation and policy scan both).
CROSS_SCOPE_READS = (
    "logs:StartQuery", "logs:StopQuery", "logs:GetQueryResults", "logs:DescribeQueries",
    "logs:GetLogRecord", "logs:DescribeQueryDefinitions",
)

# Must be denied. Writes, plus reads of data that has nothing to do with error logs.
# IAM wildcards cannot be simulated, so "iam:*" is covered by a sample of its dangerous actions.
WRITE_ACTIONS = (
    "logs:DeleteLogGroup", "logs:DeleteLogStream", "logs:CreateLogGroup", "logs:PutLogEvents",
    "logs:PutRetentionPolicy", "logs:PutSubscriptionFilter", "logs:PutMetricFilter",
    "logs:PutResourcePolicy", "logs:CreateExportTask", "logs:AssociateKmsKey",
    "logs:DisassociateKmsKey", "logs:TagResource",
    "cloudwatch:PutMetricAlarm", "cloudwatch:DeleteAlarms", "cloudwatch:SetAlarmState",
    "cloudwatch:DisableAlarmActions", "cloudwatch:PutMetricData", "cloudwatch:PutDashboard",
    "elasticloadbalancing:DeleteLoadBalancer", "elasticloadbalancing:ModifyListener",
    "elasticloadbalancing:RegisterTargets", "elasticloadbalancing:DeregisterTargets",
    "iam:CreateUser", "iam:CreateAccessKey", "iam:CreateRole", "iam:DeleteRole",
    "iam:AttachRolePolicy", "iam:PutRolePolicy", "iam:UpdateAssumeRolePolicy", "iam:PassRole",
    "sts:AssumeRole",
    "s3:PutObject", "s3:DeleteObject", "s3:GetObject", "s3:PutBucketPolicy",
    "ec2:TerminateInstances", "ec2:RunInstances", "ec2:AuthorizeSecurityGroupIngress",
    "lambda:UpdateFunctionCode", "lambda:InvokeFunction",
    "ecs:UpdateService", "ecs:RunTask",
    "rds:DeleteDBInstance", "dynamodb:DeleteTable", "dynamodb:PutItem",
    "secretsmanager:GetSecretValue", "ssm:GetParameter", "kms:Decrypt",
    "sqs:SendMessage", "sns:Publish",
) + CROSS_SCOPE_READS

# Allow statements may only use action patterns covered by these (case-insensitive), and none
# that covers an action in CROSS_SCOPE_READS (so logs:Describe*, logs:Get* and logs:* fail).
READ_ONLY_PATTERNS = (
    "logs:describe*", "logs:get*", "logs:list*", "logs:filterlogevents",
    "logs:startlivetail", "logs:stoplivetail",
    "cloudwatch:describe*", "cloudwatch:get*", "cloudwatch:list*",
    "elasticloadbalancing:describe*",
)


# The agency board's per-client read role: exactly the collector's CLIENT_ROLE_ACTIONS (a
# test on the board's side holds the two equal) and nothing else may be granted.
FLEET_REQUIRED_ACTIONS = (
    "cloudwatch:DescribeAlarms",
    "acm:ListCertificates",
    "acm:DescribeCertificate",
    "ce:GetCostAndUsage",
)
FLEET_WRITE_ACTIONS = WRITE_ACTIONS + (
    "acm:DeleteCertificate", "acm:ExportCertificate", "acm:ImportCertificate", "acm:RequestCertificate",
    "ce:CreateAnomalyMonitor", "ce:DeleteAnomalyMonitor", "ce:UpdateCostAllocationTagsStatus",
    "logs:FilterLogEvents", "logs:GetLogEvents", "cloudwatch:GetMetricData",
)
FLEET_READ_ONLY_PATTERNS = tuple(a.lower() for a in FLEET_REQUIRED_ACTIONS)


# Reads of values (not metadata), refused by the parity and receipt profiles on top of
# WRITE_ACTIONS. Lambda's GetFunction* return the function's environment variables.
VALUE_READS = (
    "ssm:GetParameter", "ssm:GetParameters", "ssm:GetParametersByPath", "ssm:GetParameterHistory",
    "secretsmanager:GetSecretValue", "secretsmanager:BatchGetSecretValue",
    "kms:Decrypt", "kms:GenerateDataKey",
    "lambda:GetFunction", "lambda:GetFunctionConfiguration",
    "ecs:ExecuteCommand", "ssm:StartSession", "ssm:SendCommand",
    "dynamodb:GetItem", "dynamodb:Scan", "rds-data:ExecuteStatement",
)

# parity/iam/parity-role.yaml (= parity-read-only-policy.json): metadata only. CloudTrail
# LookupEvents is the template's opt-in statement: allowed, reported (not fatal) if denied.
PARITY_REQUIRED_ACTIONS = (
    "ssm:DescribeParameters",
    "secretsmanager:ListSecrets",
    "secretsmanager:DescribeSecret",
    "ecs:ListServices",
    "ecs:DescribeServices",
    "ecs:DescribeTaskDefinition",
    "lambda:ListFunctions",
    "sts:GetCallerIdentity",
)
PARITY_EXPECTED_ACTIONS = ("cloudtrail:LookupEvents",)
PARITY_WRITE_ACTIONS = tuple(dict.fromkeys(WRITE_ACTIONS + VALUE_READS + (
    "ssm:PutParameter", "ssm:DeleteParameter", "ssm:LabelParameterVersion",
    "secretsmanager:PutSecretValue", "secretsmanager:UpdateSecret", "secretsmanager:DeleteSecret",
    "secretsmanager:RestoreSecret", "secretsmanager:PutResourcePolicy",
    "ecs:RegisterTaskDefinition", "ecs:DeregisterTaskDefinition", "ecs:CreateService", "ecs:DeleteService",
    "lambda:UpdateFunctionConfiguration", "lambda:CreateFunction", "lambda:DeleteFunction",
    "lambda:AddPermission",
    "cloudtrail:StopLogging", "cloudtrail:DeleteTrail", "cloudtrail:UpdateTrail",
    "ce:GetCostAndUsage",
)))

# receipt/iam/receipt-role.yaml (= receipt-ce-read-policy.json): ce:GetCostAndUsage only.
RECEIPT_REQUIRED_ACTIONS = ("ce:GetCostAndUsage",)
RECEIPT_WRITE_ACTIONS = tuple(dict.fromkeys(WRITE_ACTIONS + VALUE_READS + (
    "ce:CreateAnomalyMonitor", "ce:DeleteAnomalyMonitor", "ce:CreateCostCategoryDefinition",
    "ce:UpdateCostAllocationTagsStatus", "ce:CreateAnomalySubscription",
    "ce:GetCostAndUsageWithResources",
    "ssm:DescribeParameters", "secretsmanager:ListSecrets", "lambda:ListFunctions",
    "cloudwatch:GetMetricData", "logs:FilterLogEvents",
)))

# The sub GitHub OIDC must carry: repo:ORG/REPO or the immutable repo:ORG@ID/REPO@ID, then
# the branch or environment form the template writes. No wildcard anywhere.
_SUBJECT = r"repo:[A-Za-z0-9][A-Za-z0-9-]{0,38}(?:@[0-9]{1,20})?/[A-Za-z0-9_.-]{1,100}(?:@[0-9]{1,20})?"
PARITY_SUB = re.compile(rf"^{_SUBJECT}:(?:ref:refs/heads/[A-Za-z0-9_./-]{{1,255}}|environment:[A-Za-z0-9_. -]{{1,255}})$")
RECEIPT_SUB = re.compile(rf"^{_SUBJECT}:environment:[A-Za-z0-9_. -]{{1,255}}$")
# The dawnfix read role: the branch or environment form (StringEquals), as Parity. With
# BindWorkflow=true (the repository's OIDC sub template includes job_workflow_ref), the one
# StringLike form allowed: that subject followed by the reusable Dawnfix workflow at any ref.
DAWNFIX_SUB = PARITY_SUB
DAWNFIX_WORKFLOW_SUB = re.compile(
    rf"^{_SUBJECT}:(?:ref:refs/heads/[A-Za-z0-9_./-]{{1,255}}|environment:[A-Za-z0-9_. -]{{1,255}})"
    r":job_workflow_ref:dawnfix/dawnfix/\.github/workflows/dawnfix\.yml@\*$")
GITHUB_AUD = "sts.amazonaws.com"
GITLAB_AUD = re.compile(r"^https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?/?$")


@dataclass(frozen=True)
class RoleProfile:
    name: str
    required: tuple[str, ...]
    expected: tuple[str, ...]
    writes: tuple[str, ...]
    read_only_patterns: tuple[str, ...]
    log_group_scoped: frozenset[str]
    # Cross-account trust (an AWS principal) must carry an sts:ExternalId condition.
    external_id_required: bool = False
    # When set: the trust is GitHub OIDC only, and every sub value must match this exactly.
    oidc_sub: re.Pattern | None = None
    oidc_sub_form: str = ""
    # Actions scoped to alarm names (AlarmNamePrefix): checked on alarm ARNs, not only on "*".
    alarm_scoped: frozenset[str] = frozenset()
    # With oidc_sub: the CI OIDC issuers the trust may name besides GitHub (gitlab, bitbucket).
    other_oidc: tuple[str, ...] = ()
    # With oidc_sub: a StringLike sub form also accepted (the dawnfix role's BindWorkflow form).
    oidc_sub_like: re.Pattern | None = None


ROLE_PROFILES: dict[str, RoleProfile] = {
    "dawnfix": RoleProfile("dawnfix", REQUIRED_READ_ACTIONS, EXPECTED_READ_ACTIONS, WRITE_ACTIONS,
                             READ_ONLY_PATTERNS, frozenset(LOG_GROUP_SCOPED),
                             oidc_sub=DAWNFIX_SUB,
                             oidc_sub_form="repo:ORG/REPO (or repo:ORG@ID/REPO@ID):ref:refs/heads/BRANCH or :environment:NAME"
                                           " (StringEquals), or that followed by :job_workflow_ref:dawnfix/dawnfix/"
                                           ".github/workflows/dawnfix.yml@* (StringLike, BindWorkflow=true)",
                             alarm_scoped=frozenset({DESCRIBE_ALARMS}),
                             other_oidc=("gitlab", "bitbucket"),
                             oidc_sub_like=DAWNFIX_WORKFLOW_SUB),
    "fleet": RoleProfile("fleet", FLEET_REQUIRED_ACTIONS, (), FLEET_WRITE_ACTIONS, FLEET_READ_ONLY_PATTERNS,
                         frozenset(), external_id_required=True),
    "parity": RoleProfile("parity", PARITY_REQUIRED_ACTIONS, PARITY_EXPECTED_ACTIONS, PARITY_WRITE_ACTIONS,
                          tuple(a.lower() for a in PARITY_REQUIRED_ACTIONS + PARITY_EXPECTED_ACTIONS), frozenset(),
                          oidc_sub=PARITY_SUB,
                          oidc_sub_form="repo:ORG/REPO (or repo:ORG@ID/REPO@ID):ref:refs/heads/BRANCH or :environment:NAME",
                          other_oidc=("gitlab", "bitbucket")),
    "receipt": RoleProfile("receipt", RECEIPT_REQUIRED_ACTIONS, (), RECEIPT_WRITE_ACTIONS,
                           tuple(a.lower() for a in RECEIPT_REQUIRED_ACTIONS), frozenset(),
                           oidc_sub=RECEIPT_SUB,
                           oidc_sub_form="repo:ORG/REPO (or repo:ORG@ID/REPO@ID):environment:NAME"),
}
DEFAULT_PROFILE = ROLE_PROFILES["dawnfix"]

# Parity's opt-outs (parity/iam/parity-role.yaml IncludeLambdaEnv / IncludeEcsEnv = false):
# lambda:ListFunctions and ecs:DescribeTaskDefinition return plain environment values, which
# IAM cannot filter out. Left out of the role, they must then be denied.
PARITY_LAMBDA_ACTIONS = ("lambda:ListFunctions",)
PARITY_ECS_ACTIONS = ("ecs:ListServices", "ecs:DescribeServices", "ecs:DescribeTaskDefinition")
OPT_OUT_HINTS = {**{a: " (deployed with IncludeLambdaEnv=false? pass --no-lambda-env)" for a in PARITY_LAMBDA_ACTIONS},
                 **{a: " (deployed with IncludeEcsEnv=false? pass --no-ecs-env)" for a in PARITY_ECS_ACTIONS}}


def without(profile: RoleProfile, actions, must_be_denied: bool = True) -> RoleProfile:
    """The profile with `actions` no longer required (and, by default, required to be denied)."""
    actions = tuple(actions)
    return replace(
        profile,
        required=tuple(a for a in profile.required if a not in actions),
        expected=tuple(a for a in profile.expected if a not in actions),
        writes=tuple(dict.fromkeys(profile.writes + (actions if must_be_denied else ()))),
        read_only_patterns=tuple(p for p in profile.read_only_patterns
                                 if not (must_be_denied and p in {a.lower() for a in actions})),
        alarm_scoped=frozenset(a for a in profile.alarm_scoped if a not in actions),
    )


class UsageError(Exception):
    pass


@dataclass
class Report:
    role_arn: str
    allowed_writes: list[str] = field(default_factory=list)  # "action on resource"
    denied_required: list[str] = field(default_factory=list)
    denied_expected: list[str] = field(default_factory=list)
    extra_grants: list[str] = field(default_factory=list)  # "policy: action"
    trust_problems: list[str] = field(default_factory=list)
    outside_reads: list[str] = field(default_factory=list)  # "action on log group" (--outside-log-group)
    unchecked: list[str] = field(default_factory=list)
    # dawnfix profile: "*" (every alarm), "prefix:<p>" (AlarmNamePrefix), "off" (not granted)
    alarm_scope: str | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (self.allowed_writes or self.denied_required or self.extra_grants or self.trust_problems
                    or self.outside_reads)

    def as_dict(self) -> dict:
        return {
            "role_arn": self.role_arn,
            "ok": self.ok,
            "allowed_writes": self.allowed_writes,
            "denied_required": self.denied_required,
            "denied_expected": self.denied_expected,
            "extra_grants": self.extra_grants,
            "trust_problems": self.trust_problems,
            "outside_reads": self.outside_reads,
            "unchecked": self.unchecked,
            "alarm_scope": self.alarm_scope,
            "notes": self.notes,
        }


def parse_role_arn(arn: str) -> tuple[str, str, str]:
    """(partition, account, role name)."""
    m = ROLE_ARN.match(arn or "")
    if not m:
        raise UsageError(f"not an IAM role ARN: {arn!r}")
    return m.group(1), m.group(2), m.group(3)


def log_group_arn(partition: str, region: str, account: str, name: str) -> str:
    return f"arn:{partition}:logs:{region}:{account}:log-group:{name}"


def alarm_arn(partition: str, region: str, account: str, name: str) -> str:
    return f"arn:{partition}:cloudwatch:{region}:{account}:alarm:{name}"


def outside_alarm_name(prefix: str) -> str:
    """An alarm name that does not start with prefix."""
    name = OUTSIDE_ALARM
    while name.startswith(prefix):
        name = "x" + name
    return name


def alarm_grants(docs: list[tuple[str, dict]], action: str = DESCRIBE_ALARMS) -> list[tuple[str, str]]:
    """(policy, resource) for every Allow that grants `action`, by name or by a wildcard such as
    cloudwatch:Describe* or cloudwatch:*. An Allow with NotAction that does not exclude it counts
    as a grant on its resources too."""
    found = []
    for source, doc in docs:
        for st in _as_list(doc.get("Statement")):
            if st.get("Effect") != "Allow":
                continue
            if "NotAction" in st:
                grants = not any(fnmatch.fnmatchcase(action.lower(), str(x).lower()) for x in _as_list(st["NotAction"]))
            else:
                grants = any(fnmatch.fnmatchcase(action.lower(), str(x).lower()) for x in _as_list(st.get("Action")))
            if not grants:
                continue
            resources = _as_list(st.get("Resource")) if "NotResource" not in st else ["*"]
            found.extend((source, str(r)) for r in resources)
    return found


def grant_prefix(resource: str) -> str | None:
    """PREFIX when `resource` is arn:...:alarm:PREFIX* with no other wildcard, else None."""
    m = ALARM_ARN.match(resource)
    if m and m.group(1).endswith("*") and not any(c in m.group(1)[:-1] for c in "*?"):
        return m.group(1)[:-1]
    return None


def alarm_prefixes(docs: list[tuple[str, dict]], action: str = DESCRIBE_ALARMS) -> list[str]:
    """The alarm-name prefixes Allow statements grant `action` on (arn:...:alarm:PREFIX*)."""
    return list(dict.fromkeys(p for _, r in alarm_grants(docs, action) if (p := grant_prefix(r)) is not None))


def exact_prefix_grant(resource: str, partition: str, region: str, account: str, prefix: str) -> bool:
    """arn:<partition>:cloudwatch:<region or *>:<account>:alarm:<prefix>*, and nothing wider."""
    return resource in (f"arn:{partition}:cloudwatch:{r}:{account}:alarm:{prefix}*" for r in (region, "*"))


def simulate(iam, role_arn: str, actions, resource: str = "*") -> dict[str, str]:
    """action -> EvalDecision ('allowed', 'explicitDeny', 'implicitDeny')."""
    out: dict[str, str] = {}
    kwargs = {"PolicySourceArn": role_arn, "ActionNames": list(actions), "ResourceArns": [resource]}
    while True:
        resp = iam.simulate_principal_policy(**kwargs)
        for r in resp.get("EvaluationResults", []):
            out[r["EvalActionName"]] = r["EvalDecision"]
        if not resp.get("IsTruncated"):
            return out
        kwargs["Marker"] = resp["Marker"]


def _doc(raw) -> dict:
    """IAM returns policy documents URL-encoded; boto3 usually decodes them already."""
    if isinstance(raw, dict):
        return raw
    return json.loads(urllib.parse.unquote(raw))


def _pages(call, key: str, **kwargs):
    while True:
        resp = call(**kwargs)
        yield from resp.get(key, [])
        if not resp.get("IsTruncated"):
            return
        kwargs["Marker"] = resp["Marker"]


def policy_documents(iam, role_name: str) -> list[tuple[str, dict]]:
    docs = []
    for name in _pages(iam.list_role_policies, "PolicyNames", RoleName=role_name):
        resp = iam.get_role_policy(RoleName=role_name, PolicyName=name)
        docs.append((f"inline:{name}", _doc(resp["PolicyDocument"])))
    for att in _pages(iam.list_attached_role_policies, "AttachedPolicies", RoleName=role_name):
        pol = iam.get_policy(PolicyArn=att["PolicyArn"])["Policy"]
        ver = iam.get_policy_version(PolicyArn=att["PolicyArn"], VersionId=pol["DefaultVersionId"])
        docs.append((f"attached:{att['PolicyName']}", _doc(ver["PolicyVersion"]["Document"])))
    return docs


def _as_list(v) -> list:
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def action_is_read_only(pattern: str, allowed_patterns=READ_ONLY_PATTERNS) -> bool:
    p = pattern.lower()
    if allowed_patterns is not READ_ONLY_PATTERNS and any(c in p for c in "*?"):
        # A profile with exact actions only: a wildcard grant is never inside it.
        return False
    if any(fnmatch.fnmatchcase(a.lower(), p) for a in CROSS_SCOPE_READS):
        return False
    return any(fnmatch.fnmatchcase(p, allowed) for allowed in allowed_patterns)


def extra_grants(docs: list[tuple[str, dict]], allowed_patterns=READ_ONLY_PATTERNS) -> list[str]:
    found = []
    for source, doc in docs:
        for st in _as_list(doc.get("Statement")):
            if st.get("Effect") != "Allow":
                continue
            if "NotAction" in st:
                found.append(f"{source}: Allow with NotAction (grants everything not listed)")
                continue
            for action in _as_list(st.get("Action")):
                if not action_is_read_only(action, allowed_patterns):
                    found.append(f"{source}: {action}")
    return found


def _ci_issuer(federated: str, other_oidc) -> str:
    """'gitlab' or 'bitbucket' when the provider ARN names that CI's OIDC issuer (and it is allowed), else ''."""
    issuer = str(federated).split(":oidc-provider/", 1)[-1] if ":oidc-provider/" in str(federated) else ""
    if "gitlab" in other_oidc and issuer == GITLAB_OIDC:
        return "gitlab"
    if "bitbucket" in other_oidc and BITBUCKET_OIDC.match(issuer):
        return "bitbucket"
    return ""


def _ci_oidc_problems(kind: str, issuer: str, cond: dict, expect_sub: str | None) -> list[str]:
    """GitLab: aud and one exact StringEquals sub of the template's form. Bitbucket: the
    workspace audience (StringEquals) and a StringLike sub pinned to one repository."""
    keys: dict = {}
    for op, kv in cond.items():
        for k, v in kv.items():
            keys.setdefault(k, []).append((op, _as_list(v)))
    name = "GitLab" if kind == "gitlab" else "Bitbucket"
    problems = []
    auds = keys.get(f"{issuer}:aud")
    if not auds:
        problems.append(f"{name} OIDC trust without an aud condition")
    elif kind == "gitlab" and any(op != "StringEquals" or not all(GITLAB_AUD.match(str(v)) for v in vs) for op, vs in auds):
        problems.append(f"{name} OIDC aud is not the exact GitLab URL (https://HOST, StringEquals)")
    elif kind == "bitbucket" and any(op != "StringEquals" or not all(BITBUCKET_AUD.match(str(v)) for v in vs) for op, vs in auds):
        problems.append(f"{name} OIDC aud is not one workspace's audience (ari:cloud:bitbucket::workspace/UUID)")
    subs = keys.get(f"{issuer}:sub")
    if not subs:
        problems.append(f"{name} OIDC trust without a sub condition: any {'project' if kind == 'gitlab' else 'repository'} could assume it")
        return problems
    for op, values in subs:
        for v in values:
            if kind == "gitlab":
                ok = op == "StringEquals" and GITLAB_SUB.match(str(v))
                form = "project_path:GROUP/PROJECT:ref_type:branch:ref:BRANCH (StringEquals)"
            else:
                ok = op == "StringLike" and BITBUCKET_SUB.match(str(v))
                form = "{REPO-UUID}:{ENV-UUID}:* (StringLike; one deployment environment, never the whole repository)"
            if not ok:
                problems.append(f"sub condition {v!r} ({op}) is not the template's exact form, {form}")
            elif expect_sub is not None and str(v) != expect_sub:
                problems.append(f"sub condition {v!r} is not the expected {expect_sub!r}")
    return problems


def trust_problems(trust: dict, external_id_required: bool = False, oidc_sub: re.Pattern | None = None,
                   oidc_sub_form: str = "", expect_sub: str | None = None, other_oidc=(),
                   oidc_sub_like: re.Pattern | None = None) -> list[str]:
    """With oidc_sub: the role must trust GitHub OIDC only (or, with other_oidc, GitLab or
    Bitbucket OIDC), with subs of the template's form (and equal to expect_sub when given)."""
    problems = []
    oidc_statements = 0
    for st in _as_list(trust.get("Statement")):
        if st.get("Effect") != "Allow":
            continue
        principal = st.get("Principal")
        if principal == "*" or (isinstance(principal, dict) and "*" in _as_list(principal.get("AWS"))):
            problems.append("trust policy allows any principal")
            continue
        # GitLab or Bitbucket OIDC: held to the templates' exact forms for every role (the dawnfix
        # role's GitLab and Bitbucket templates too); for a GitHub-only profile, refused below.
        feds = _as_list(principal.get("Federated")) if isinstance(principal, dict) else []
        others = [k for k in principal if k != "Federated"] if isinstance(principal, dict) else [principal]
        allowed_ci = other_oidc if oidc_sub is not None else ("gitlab", "bitbucket")
        ci = {_ci_issuer(f, allowed_ci) for f in feds}
        if not others and len(feds) == 1 and ci - {""}:
            (kind,) = ci
            oidc_statements += 1
            problems += _ci_oidc_problems(kind, str(feds[0]).split(":oidc-provider/", 1)[1],
                                          st.get("Condition") or {}, expect_sub)
            continue
        if oidc_sub is not None:
            if others or not feds or any(not str(f).endswith(f"oidc-provider/{GITHUB_OIDC}") for f in feds):
                problems.append("trust policy allows a principal other than "
                                + ("GitHub, GitLab or Bitbucket OIDC" if other_oidc else "GitHub OIDC") + ": "
                                + json.dumps(principal, sort_keys=True))
                continue
        if external_id_required and isinstance(principal, dict) and principal.get("AWS"):
            cond = st.get("Condition") or {}
            ids = [v for op, kv in cond.items() if op in ("StringEquals", "StringLike") for k, v in kv.items()
                   if k.lower() == "sts:externalid"]
            if not ids or any(not str(x) or "*" in str(x) for v in ids for x in _as_list(v)):
                problems.append("cross-account trust without an exact sts:ExternalId condition (confused deputy)")
        federated = _as_list(principal.get("Federated")) if isinstance(principal, dict) else []
        if not any(str(f).endswith(f"oidc-provider/{GITHUB_OIDC}") for f in federated):
            continue
        cond = st.get("Condition") or {}
        keys = {}
        for op, kv in cond.items():
            for k, v in kv.items():
                keys.setdefault(k, []).append((op, _as_list(v)))
        oidc_statements += 1
        auds = keys.get(f"{GITHUB_OIDC}:aud")
        if not auds:
            problems.append("GitHub OIDC trust without an aud condition")
        elif any(op not in ("StringEquals", "StringLike") or any(str(v) != GITHUB_AUD for v in vs) for op, vs in auds):
            # The literal value: under StringLike it has no wildcard to widen it.
            problems.append(f"GitHub OIDC aud is not exactly {GITHUB_AUD!r}")
        subs = keys.get(f"{GITHUB_OIDC}:sub")
        if not subs:
            problems.append("GitHub OIDC trust without a sub condition: any GitHub repo could assume it")
            continue
        for op, values in subs:
            for v in values:
                m = re.match(r"^repo:([^/:]+)/([^:]+):", str(v))
                if not m or "*" in m.group(1) or "*" in m.group(2):
                    problems.append(f"sub condition {v!r} ({op}) is not pinned to one repository")
                elif oidc_sub is not None and not (
                        (op == "StringEquals" and oidc_sub.match(str(v)))
                        or (op == "StringLike" and oidc_sub_like is not None and oidc_sub_like.match(str(v)))):
                    problems.append(f"sub condition {v!r} ({op}) is not the template's exact form, {oidc_sub_form}")
                elif expect_sub is not None and str(v) != expect_sub:
                    problems.append(f"sub condition {v!r} is not the expected {expect_sub!r}")
    if oidc_sub is not None and not oidc_statements:
        problems.append("trust policy does not trust " + ("GitHub, GitLab or Bitbucket OIDC" if other_oidc else "GitHub OIDC"))
    return problems


def verify(iam, role_arn: str, log_groups=(), region: str = "us-east-1",
           profile: RoleProfile = DEFAULT_PROFILE, outside_log_groups=(), expect_sub: str | None = None,
           alarm_prefix: str | None = None, no_alarms: bool = False) -> Report:
    partition, account, role_name = parse_role_arn(role_arn)
    if alarm_prefix is not None and no_alarms:
        raise UsageError("--alarm-prefix and --no-alarms contradict each other")
    if (alarm_prefix is not None or no_alarms) and not profile.alarm_scoped:
        raise UsageError(f"--alarm-prefix and --no-alarms are for the dawnfix role, not {profile.name}")
    if alarm_prefix is not None and (not alarm_prefix or any(c in alarm_prefix for c in "*?")):
        raise UsageError("--alarm-prefix takes the AlarmNamePrefix value itself, without * (e.g. staging-)")
    report = Report(role_arn)

    # 1. Simulation.
    all_reads = profile.required + profile.expected
    unscoped_reads = [a for a in all_reads if a not in profile.log_group_scoped]
    decisions = simulate(iam, role_arn, list(profile.writes) + unscoped_reads, "*")
    for a in profile.writes:
        if decisions.get(a) == "allowed":
            report.allowed_writes.append(f"{a} on *")
    # Alarm-scoped reads are settled below, once the policy documents are read.
    alarm_reads = [a for a in unscoped_reads if a in profile.alarm_scoped]
    for a in unscoped_reads:
        if a not in alarm_reads and decisions.get(a) != "allowed":
            hint = OPT_OUT_HINTS.get(a, "") if profile.name == "parity" else ""
            (report.denied_required if a in profile.required else report.denied_expected).append(f"{a} on *{hint}")

    scoped_reads = [a for a in all_reads if a in profile.log_group_scoped]
    log_writes = [a for a in profile.writes if a.startswith("logs:")]
    if not scoped_reads:
        if log_groups or outside_log_groups:
            report.unchecked.append(f"--log-group ignored: the {profile.name} role reads no logs")
        log_groups = outside_log_groups = ()
    elif not log_groups:
        report.unchecked.append(
            "log-group-scoped reads (" + ", ".join(scoped_reads) + "): pass --log-group to check them")
    for name in log_groups:
        arn = log_group_arn(partition, region, account, name)
        d = simulate(iam, role_arn, scoped_reads + log_writes, arn)
        for a in log_writes:
            if d.get(a) == "allowed":
                report.allowed_writes.append(f"{a} on {name}")
        for a in scoped_reads:
            if d.get(a) != "allowed":
                (report.denied_required if a in profile.required else report.denied_expected).append(f"{a} on {name}")
    # Log groups of other environments (a shared account): the scoped reads must not reach them.
    for name in outside_log_groups:
        d = simulate(iam, role_arn, scoped_reads, log_group_arn(partition, region, account, name))
        report.outside_reads.extend(f"{a} on {name}" for a in scoped_reads if d.get(a) == "allowed")

    # 2. Policy scan.
    docs = policy_documents(iam, role_name)
    report.extra_grants = extra_grants(docs, profile.read_only_patterns)

    # Alarms: every alarm ("*"), an alarm-name prefix (AlarmNamePrefix) or none (ReadAlarms=false).
    if alarm_reads:
        _check_alarms(iam, report, role_arn, (partition, region, account), alarm_reads, decisions, docs, profile,
                      alarm_prefix, no_alarms)

    # 3. Trust.
    role = iam.get_role(RoleName=role_name)["Role"]
    report.trust_problems = trust_problems(_doc(role.get("AssumeRolePolicyDocument") or {}),
                                           profile.external_id_required, profile.oidc_sub, profile.oidc_sub_form,
                                           expect_sub, profile.other_oidc, profile.oidc_sub_like)
    return report


def _denied(report: Report, profile: RoleProfile, action: str, text: str) -> None:
    (report.denied_required if action in profile.required else report.denied_expected).append(text)


def _check_alarms(iam, report: Report, role_arn: str, where: tuple[str, str, str], actions: list[str],
                  decisions: dict[str, str], docs, profile: RoleProfile, alarm_prefix: str | None,
                  no_alarms: bool) -> None:
    """Fail closed: --no-alarms means no grant at all, --alarm-prefix P means only alarm:P*, and
    without either a single scope ("*" or one prefix) is accepted and named."""
    partition, region, account = where
    grants = alarm_grants(docs)
    on_star = all(decisions.get(a) == "allowed" for a in actions)
    if no_alarms:
        # Simulated on "*", on every prefix the policy names and on an arbitrary alarm; plus the scan.
        probes = ["*"] + [alarm_arn(*where, p + PROBE_ALARM) for p in alarm_prefixes(docs)] \
            + [alarm_arn(*where, OUTSIDE_ALARM)]
        for res in dict.fromkeys(probes):
            d = decisions if res == "*" else simulate(iam, role_arn, actions, res)
            report.allowed_writes.extend(f"{a} on {res} (--no-alarms: the role must not list any alarm; "
                                         "redeploy it with ReadAlarms=false)" for a in actions if d.get(a) == "allowed")
        for source, res in grants:
            report.extra_grants.append(f"{source}: {DESCRIBE_ALARMS} on {res} (--no-alarms: ReadAlarms=false grants none)")
        report.alarm_scope = "off" if not (grants or report.allowed_writes) else "*"
        return
    if alarm_prefix is not None:
        report.alarm_scope = f"prefix:{alarm_prefix}"
        for source, res in grants:
            if not exact_prefix_grant(res, partition, region, account, alarm_prefix):
                report.outside_reads.append(f"{DESCRIBE_ALARMS} granted on {res} ({source}): wider than, or other "
                                            f"than, alarms named {alarm_prefix}*")
        if on_star:
            report.outside_reads.extend(f"{a} on * (outside {alarm_prefix}*)" for a in actions)
        _check_alarm_prefix(iam, report, role_arn, where, actions, alarm_prefix, profile)
        return
    scopes = list(dict.fromkeys(res for _, res in grants))
    if on_star:
        report.alarm_scope = "*"
        report.notes.append(f"{', '.join(actions)} is granted on every alarm in the account (no AlarmNamePrefix); "
                            "in an account shared with other environments deploy with AlarmNamePrefix (and "
                            "check with --alarm-prefix), or ReadAlarms=false when alarms are off")
        if len(scopes) > 1:
            report.outside_reads.append(f"{DESCRIBE_ALARMS} granted on several scopes ({', '.join(scopes)}): one "
                                        "scope only; pass --alarm-prefix PREFIX to check a prefix-scoped role")
        return
    prefixes = alarm_prefixes(docs)
    granted = []
    for prefix in prefixes:
        d = simulate(iam, role_arn, actions, alarm_arn(*where, prefix + PROBE_ALARM))
        if all(d.get(a) == "allowed" for a in actions):
            granted.append(prefix)
    if not granted:
        for a in actions:
            _denied(report, profile, a, f"{a} on *"
                    + (f" and on alarms named {', '.join(p + '*' for p in prefixes)}" if prefixes else "")
                    + " (a role deployed with AlarmNamePrefix: pass --alarm-prefix PREFIX;"
                      " with ReadAlarms=false: pass --no-alarms)")
        return
    report.alarm_scope = "prefix:" + ",".join(granted)
    if len(scopes) > 1:
        # Several prefixes, or a prefix next to some other resource: not one scope, not accepted.
        report.outside_reads.append(f"{DESCRIBE_ALARMS} granted on several scopes ({', '.join(scopes)}): the "
                                    "role must grant one AlarmNamePrefix only; check it with --alarm-prefix PREFIX")
    else:
        report.notes.append(f"{', '.join(actions)} is scoped to alarms named {granted[0]}* (AlarmNamePrefix, read "
                            "from the role's policy); alarm_prefix in .dawnfix.yml must be the same")
    for prefix in granted:
        _check_alarm_prefix(iam, report, role_arn, where, actions, prefix, profile, inside_checked=True)


def _check_alarm_prefix(iam, report: Report, role_arn: str, where: tuple[str, str, str], actions: list[str],
                        prefix: str, profile: RoleProfile, inside_checked: bool = False) -> None:
    """Allowed on an alarm named PREFIX..., denied on one outside it."""
    if not inside_checked:
        d = simulate(iam, role_arn, actions, alarm_arn(*where, prefix + PROBE_ALARM))
        for a in actions:
            if d.get(a) != "allowed":
                _denied(report, profile, a, f"{a} on alarms named {prefix}* (is the role's AlarmNamePrefix {prefix!r}?)")
    outside = outside_alarm_name(prefix)
    d = simulate(iam, role_arn, actions, alarm_arn(*where, outside))
    report.outside_reads.extend(f"{a} on alarm {outside} (outside {prefix}*)" for a in actions if d.get(a) == "allowed")


def render(report: Report) -> str:
    lines = [f"{report.role_arn}: {'read-only, OK' if report.ok else 'REFUSED'}"]
    if report.alarm_scope == "*":
        lines.append("  alarms: every alarm in the account (cloudwatch:DescribeAlarms on *)")
    elif report.alarm_scope == "off":
        lines.append("  alarms: none readable (ReadAlarms=false)")
    elif report.alarm_scope:
        names = ", ".join(p + "*" for p in report.alarm_scope.split(":", 1)[1].split(","))
        lines.append(f"  alarms: only those named {names} (AlarmNamePrefix)")
    for title, items in (
        ("write or out-of-scope actions allowed", report.allowed_writes),
        ("required read actions denied", report.denied_required),
        ("grants outside the read-only scope", report.extra_grants),
        ("trust policy", report.trust_problems),
        ("reads allowed outside the scope (--outside-log-group: narrow LogGroupPrefix, LogGroupPrefix2-4; "
         "alarms: AlarmNamePrefix)", report.outside_reads),
        ("expected read actions denied (not fatal)", report.denied_expected),
        ("not checked", report.unchecked),
        ("notes", report.notes),
    ):
        if items:
            lines.append(f"  {title}:")
            lines.extend(f"    - {x}" for x in items)
    return "\n".join(lines)


def main(argv=None, iam=None) -> int:
    p = argparse.ArgumentParser(description="Check that a Dawnfix AWS role is read-only.")
    p.add_argument("role_arn")
    p.add_argument("--log-group", action="append", default=[], help="log group to check scoped reads against (repeat)")
    p.add_argument("--outside-log-group", action="append", default=[],
                   help="log group the role must NOT read, e.g. production's in an account shared with staging (repeat)")
    p.add_argument("--region", default="us-east-1", help="region of the log groups (default us-east-1)")
    p.add_argument("--profile", default="dawnfix", metavar="{" + ",".join(ROLE_PROFILES) + "}",
                   help="which role this is: dawnfix (error-log read role, default), fleet "
                        "(the agency board's per-client read role), parity (parity/iam/parity-role.yaml) "
                        "or receipt (receipt/iam/receipt-role.yaml)")
    p.add_argument("--expect-sub", metavar="SUB",
                   help="the exact OIDC sub the trust must allow, e.g. "
                        "repo:ORG/REPO:environment:dawnfix-receipt (or repo:ORG@ID/REPO@ID:...); for parity also "
                        "project_path:GROUP/PROJECT:ref_type:branch:ref:main (GitLab) or {REPO-UUID}:{ENV-UUID}:* (Bitbucket)")
    p.add_argument("--alarm-prefix", metavar="PREFIX",
                   help="dawnfix role deployed with AlarmNamePrefix=PREFIX: DescribeAlarms must be allowed on "
                        "alarms named PREFIX* and denied on others")
    p.add_argument("--no-alarms", action="store_true",
                   help="dawnfix role deployed with ReadAlarms=false (alarms off): DescribeAlarms is not required")
    p.add_argument("--no-lambda-env", action="store_true",
                   help="parity role deployed with IncludeLambdaEnv=false: lambda:ListFunctions must be denied")
    p.add_argument("--no-ecs-env", action="store_true",
                   help="parity role deployed with IncludeEcsEnv=false: the ECS reads must be denied")
    p.add_argument("--aws-profile", help="AWS profile for the caller (not the role)")
    p.add_argument("--json", action="store_true", help="print the report as JSON")
    args = p.parse_args(argv)
    aws_profile = args.aws_profile
    if args.profile not in ROLE_PROFILES:
        # Before role profiles, --profile was the caller's AWS profile.
        print(f"verify_readonly: --profile {args.profile!r} is not a role profile; using it as --aws-profile "
              f"(role profiles: {', '.join(ROLE_PROFILES)})", file=sys.stderr)
        aws_profile = aws_profile or args.profile
        args.profile = "dawnfix"
    try:
        parse_role_arn(args.role_arn)
        profile = ROLE_PROFILES[args.profile]
        if (args.no_lambda_env or args.no_ecs_env) and profile.name != "parity":
            raise UsageError("--no-lambda-env and --no-ecs-env are for --profile parity")
        if args.no_lambda_env:
            profile = without(profile, PARITY_LAMBDA_ACTIONS)
        if args.no_ecs_env:
            profile = without(profile, PARITY_ECS_ACTIONS)
        if iam is None:
            import boto3
            iam = boto3.session.Session(profile_name=aws_profile).client("iam")
        report = verify(iam, args.role_arn, args.log_group, args.region, profile,
                        args.outside_log_group, args.expect_sub, args.alarm_prefix, args.no_alarms)
    except UsageError as e:
        print(f"verify_readonly: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # botocore ClientError, NoCredentialsError, ...
        code = getattr(e, "response", {}).get("Error", {}).get("Code") if hasattr(e, "response") else None
        print(f"verify_readonly: AWS error: {code or type(e).__name__}", file=sys.stderr)
        return 2
    print(json.dumps(report.as_dict(), indent=2) if args.json else render(report))
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
