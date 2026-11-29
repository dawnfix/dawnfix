# AWS: read-only role for Dawnfix

`dawnfix-read-role.yaml` creates one IAM role that the dawnfix workflow of **one GitHub
repository** can assume through GitHub OIDC. No access keys exist anywhere.

| What | Value |
|---|---|
| Trust | `token.actions.githubusercontent.com`, `aud = sts.amazonaws.com`, `sub = repo:ORG/REPO:ref:refs/heads/BRANCH` (or `repo:ORG/REPO:environment:NAME` when `Environment` is set; `SubjectPrefix` replaces `repo:ORG/REPO` for the immutable subject, below). Exact match, no wildcards. With `BindWorkflow=true`, that subject followed by `:job_workflow_ref:dawnfix/dawnfix/.github/workflows/dawnfix.yml@*` (below) |
| Logs | `FilterLogEvents` on log groups matching `LogGroupPrefix` (required since 0.7.0, no default; `init` prints it from `.dawnfix.yml`) and, when set, `LogGroupPrefix2`, `LogGroupPrefix3`, `LogGroupPrefix4`. Nothing else: no Logs Insights, no `logs:Describe*` |
| CloudWatch | `DescribeAlarms` (on alarms named `AlarmNamePrefix*` when that is set, else every alarm; not at all with `ReadAlarms=false`), `GetMetricData` (account-wide: it takes no resource) |
| ELB | `DescribeLoadBalancers`, `DescribeTargetGroups` (account-wide: they take no resource) |
| Session | `MaxSessionDuration` 3600 s; the workflow asks for 900 s |
| Output | `RoleArn`: put it in the repo variable `DAWNFIX_AWS_ROLE_ARN` and in `role:` of `.dawnfix.yml` |

Nothing else: no S3, no Secrets Manager, no SSM, no writes of any kind. These are exactly the
five calls dawnfix-core makes (`core/src/dawnfix_core/sources/aws.py`; its client allowlist
refuses any other before the request is built).

**Changed in 0.5.1 (security).** The role of 0.5.0 and earlier also granted `logs:StartQuery`,
`logs:StopQuery`, `logs:GetQueryResults` and `logs:Describe*` on `*`. `GetQueryResults` cannot be
scoped to a log group, so with `logs:DescribeQueries` the role could list and read the results of
any principal's Logs Insights queries in the account, past `LogGroupPrefix`. Dawnfix never called
them. Update the stack with the 0.5.1 template (`aws cloudformation deploy` with the same stack
name and parameters); `verify_readonly.py` 0.5.1 refuses a role that still has them. The same
holds for the GitLab and Bitbucket templates, and `GetLogEvents`, `GetMetricStatistics`,
`ListMetrics` and `DescribeTargetHealth`, which core does not call either, are gone too.

## An account shared with other environments

When the account also holds production (or any environment Dawnfix should not see), know what
IAM can narrow and what it cannot:

- Logs: up to four name patterns, each ending in `*`: `LogGroupPrefix` and the optional
  `LogGroupPrefix2`, `LogGroupPrefix3`, `LogGroupPrefix4`. One environment's log groups often
  have no narrow prefix in common (`/ecs/staging/*` and `/aws/lambda/staging-*`); their common prefix
  `/*` would read production too, so give each family its own pattern:

  ```sh
  --parameter-overrides ... LogGroupPrefix='/ecs/staging/*' LogGroupPrefix2='/aws/lambda/staging-*'
  ```

  `LogGroupPrefix` alone works as before (0.5.1 stacks need no change). With an extra pattern
  set, `LogGroupPrefix` must not stay `*` (the template's `Rules` refuse it). `npx dawnfix init`
  prints one pattern per log group you name (`NAME*`), merging the closest only past four, and
  then names what it merged into which pattern. Check the result with `verify_readonly.py --log-group <staging group>
  --outside-log-group <production group>`: the reads must reach the first and not the second.
- Alarms off (recommended in a shared account): `alarms: false` in `.dawnfix.yml`
  (`init --no-alarms`) and `ReadAlarms=false` here. The role then gets no
  `cloudwatch:DescribeAlarms` at all, so it cannot list any alarm (the default, `true`, keeps the
  grant for stacks of 0.5.3 and earlier). Leave `AlarmNamePrefix` empty: there is nothing to
  scope. Check it with `verify_readonly.py --no-alarms`. `init --no-alarms` prints both.
- Alarms on in a shared account: `alarms: true` reads every alarm in ALARM in the account, so
  set `alarm_prefix` in `.dawnfix.yml` (`init --alarm-prefix`) and the same value as
  `AlarmNamePrefix` here, which scopes `cloudwatch:DescribeAlarms` to `arn:...:alarm:<prefix>*`
  (the IAM reference lists the alarm resource for DescribeAlarms; core then calls it with that
  `AlarmNamePrefix`). Check the role with `verify_readonly.py --alarm-prefix <prefix>` (allowed
  on alarms named `<prefix>*`, denied on any other), then with the CI dry run. An `AccessDenied`
  on the AWS source means your account evaluates it differently: turn alarms off as above
  rather than leave `AlarmNamePrefix` empty (`alarm_prefix` alone filters in core, but the role
  could still list every alarm). `init --alarm-prefix` prints both.
- Load balancers (`alb`): `DescribeLoadBalancers`, `DescribeTargetGroups` and `GetMetricData`
  take no resource, so the role can list every load balancer and read any metric in the account.
  Leave `alb` out if that is not acceptable.

## Only the Dawnfix workflow (BindWorkflow, since 0.7.0)

The default trust lets any workflow run on the branch (or in the environment) assume the role:
another team's workflow on `main`, or a third-party action in one, could read raw logs. IAM can
condition GitHub's tokens on `sub` (and `aud`) only, so binding the role to the Dawnfix workflow
takes two steps:

1. Put the calling workflow into the repository's OIDC subject (repository admin):

   ```sh
   gh api -X PUT repos/ORG/REPO/actions/oidc/customization/sub -F use_default=false \
     -f 'include_claim_keys[]=repo' -f 'include_claim_keys[]=context' -f 'include_claim_keys[]=job_workflow_ref'
   ```

   Tokens then carry `repo:ORG/REPO:ref:refs/heads/main:job_workflow_ref:dawnfix/dawnfix/.github/workflows/dawnfix.yml@<ref>`.
   This changes the subject of every workflow in the repository: other roles trusting
   `repo:ORG/REPO:ref:...` must be updated too.
2. Deploy the role with `BindWorkflow=true` (`npx dawnfix init` adds it when it sees that subject).
   The trust becomes `StringLike` on that subject with the one wildcard after `dawnfix.yml@`, so
   upgrades (a new pinned commit) keep working; `verify_readonly.py` accepts this form and no other
   `StringLike`.

Only callers of the reusable workflow can use it (the copied template's workflow lives in your
repository). Without it, prefer `Environment=` with a protected environment whose deployment
branches are limited to the default branch.

## GitHub's immutable OIDC subject

A repository can switch its OIDC tokens to the immutable subject
(`gh api repos/ORG/REPO/actions/oidc/customization/sub` shows `"use_immutable_subject": true`).
Its tokens then say `repo:ORG@ORG_ID/REPO@REPO_ID:ref:refs/heads/BRANCH`, which the default
trust never matches. Pass the `sub_claim_prefix` GitHub reports as `SubjectPrefix`:

```sh
--parameter-overrides GitHubOrg=Example GitHubRepo=my-app Branch=main \
    SubjectPrefix=repo:Example@12345678/my-app@987654321 ...
```

`npx dawnfix init` reads it with `gh` and prints the parameter; `npx dawnfix doctor` warns when
the repository uses it. A subject customized with `include_claim_keys` cannot be matched by this
template: write that trust condition by hand.

## Bitbucket Pipelines

`dawnfix-read-role-bitbucket.yaml` is the same read-only role for the `dawnfix read` step of one
Bitbucket repository (Bitbucket Pipelines OIDC, `oidc: true` on the step).

```sh
aws cloudformation deploy --template-file dawnfix-read-role-bitbucket.yaml \
  --stack-name dawnfix-read-my-app --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides Workspace=my-workspace WorkspaceUuid=<uuid, no braces> \
    RepositoryUuid='{<uuid>}' EnvironmentUuid='{<dawnfix-read uuid>}' \
    CreateOIDCProvider=true RoleName=dawnfix-read-my-app LogGroupPrefix='/ecs/my-app/*'
```

- Issuer `https://api.bitbucket.org/2.0/workspaces/<workspace>/pipelines-config/identity/oidc`
  (one provider per workspace per account), audience `ari:cloud:bitbucket::workspace/<uuid>`;
  both are shown in Repository settings > Pipelines > OpenID Connect.
- Trust: `aud` equals that audience and `sub` is like `{<repository uuid>}:{<environment uuid>}:*`,
  the deployment environment `dawnfix-read` the template's read step runs in. `EnvironmentUuid`
  is required (since 0.6.1): Bitbucket's `sub` holds no branch, and IAM can only condition on
  `aud` and `sub` here, so a repository-wide `{<repository uuid>}:*` would let any branch's or
  pull request's pipeline assume the role; `verify_readonly.py` refuses that form. Restrict
  `dawnfix-read` to your main branch (Deployment permissions, Bitbucket Premium); without it,
  anyone with write access can run a branch pipeline in the environment. Below Premium that holds
  for every Dawnfix environment: a write user's branch pipeline can declare `dawnfix-read` (the
  role, so raw logs), `dawnfix-agent` (the AI key) or `dawnfix-publish` (the host token). Use
  Dawnfix on Bitbucket below Premium only where everyone with write access may see those, or
  prefer a GCP project with the `branchName` condition of `infra/gcp/setup-wif-bitbucket.sh`.
- Upgrading from 0.6.0 or earlier: create the deployment environment `dawnfix-read` (any type
  Test), update the stack with `EnvironmentUuid='{<its uuid>}'`, and take the 0.6.1 template
  (its read step declares `deployment: dawnfix-read`).
- The policy is the GitHub role's, unchanged. `RoleArn` goes in the repository variable
  `DAWNFIX_AWS_ROLE_ARN` (not secret).

## One OIDC provider per account

An AWS account can hold only one IAM OIDC provider for `token.actions.githubusercontent.com`.
Check first:

```sh
aws iam list-open-id-connect-providers \
  --query "OpenIDConnectProviderList[?ends_with(Arn, '/token.actions.githubusercontent.com')].Arn" --output text
```

`npx dawnfix init` runs that check with your own AWS credentials when it can and prints the
matching parameters; without credentials (or with `DAWNFIX_OFFLINE=1`) it prints
`CreateOIDCProvider=true` and a note. `npx dawnfix doctor` says whether the provider exists.

- Nothing printed: keep `CreateOIDCProvider=true`.
- An ARN printed: set `CreateOIDCProvider=false` and `ExistingOIDCProviderArn=<that ARN>`. The
  stack refuses to create otherwise (template `Rules`). Its client ID list must contain
  `sts.amazonaws.com` (the default for providers made for configure-aws-credentials).

Deleting a stack that created the provider deletes the provider, which breaks every other
role in the account that trusts it. Stacks for further repos should use `false`.

## Deploy with the CLI

```sh
aws cloudformation deploy \
  --template-file infra/aws/dawnfix-read-role.yaml \
  --stack-name dawnfix-read-my-app \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides \
      GitHubOrg=example-org GitHubRepo=my-app Branch=main \
      CreateOIDCProvider=true RoleName=dawnfix-read-my-app LogGroupPrefix='/ecs/my-app/*'

aws cloudformation describe-stacks --stack-name dawnfix-read-my-app \
  --query "Stacks[0].Outputs[?OutputKey=='RoleArn'].OutputValue" --output text
```

## Verify it is read-only

What `verify_readonly.py` cannot see: resource-based policies. A Secrets Manager secret, S3
bucket or KMS key policy in the same account that names the role ARN grants access on its own,
and `iam:SimulatePrincipalPolicy` without that resource policy does not evaluate it. Check that
no resource policy names the role (for example `aws secretsmanager get-resource-policy`, `aws s3api
get-bucket-policy`), or add an explicit `Deny` on value-reading actions to the role as a backstop.

Since 0.7.0 the trust of the dawnfix role is held to the template's exact form, like Parity's and
Receipt's: GitHub, GitLab or Bitbucket OIDC only, `aud` exactly `sts.amazonaws.com` (GitLab: the
GitLab URL; Bitbucket: the workspace audience), `sub` with `StringEquals` in the branch or
environment form (or the `BindWorkflow` form above). A wildcard `sub` or `aud`, another account's
root, a service principal, or a trust with no OIDC statement is refused.


`verify_readonly.py` is what the wizard runs (with the customer's own admin credentials, not
the role's) before it accepts a role, including roles the customer made by hand:

```sh
python infra/aws/verify_readonly.py arn:aws:iam::123456789012:role/dawnfix-read-my-app \
  --log-group my-api-prod --region us-east-1 [--alarm-prefix staging- | --no-alarms] \
  [--outside-log-group other-env-api] [--aws-profile admin] [--json]
```

Alarms are checked against the scope the role was deployed with. The simulator compares
resources literally, so a `DescribeAlarms` grant on `arn:...:alarm:staging-*` is denied "on `*`";
0.5.3 refused such a role ("required read actions denied: cloudwatch:DescribeAlarms on *").
Since 0.5.4:

- `--alarm-prefix PREFIX` (the role's `AlarmNamePrefix`): `DescribeAlarms` must be allowed on
  an alarm named `PREFIX...` and denied on `*` and on an alarm outside the prefix, and every
  `Allow` that grants it (by name or by `cloudwatch:Describe*`, `cloudwatch:*`) may name exactly
  `arn:<partition>:cloudwatch:<region or *>:<account>:alarm:PREFIX*`: any other resource, `*`
  included, refuses the role.
- `--no-alarms` (`ReadAlarms=false`): `DescribeAlarms` must be denied on `*`, on every alarm
  prefix the role's policies name and on an arbitrary alarm, and no `Allow` may grant it. A role
  that can still list alarms is refused: redeploy it with `ReadAlarms=false`.
- Neither: one scope is accepted, a grant on `*` or on one alarm-name prefix found in the
  role's policies (checked inside and outside as above), and the report says which (`alarms:`
  line, `alarm_scope` in `--json`). More than one (two prefixes, a prefix next to `*`) is
  refused: check such a role with `--alarm-prefix`.

1. `iam:SimulatePrincipalPolicy` (counts permission boundaries and SCPs): a fixed list of
   writes and secret reads (`logs:DeleteLogGroup`, `logs:PutLogEvents`,
   `cloudwatch:PutMetricAlarm`, a sample of `iam:*`, `s3:PutObject`, `s3:GetObject`,
   `ec2:TerminateInstances`, `secretsmanager:GetSecretValue`, ...) must be denied, against
   `*` and against each `--log-group`, and so must the Logs Insights reads whose results escape
   the log group scope (`logs:StartQuery`, `StopQuery`, `GetQueryResults`, `DescribeQueries`,
   `DescribeQueryDefinitions`, `GetLogRecord`); the five operations dawnfix-core calls must be allowed.
2. Policy scan: every `Allow` in the role's inline and attached policies must stay inside
   `logs:Describe*/Get*/List*/FilterLogEvents`, `cloudwatch:Describe*/Get*/List*`,
   `elasticloadbalancing:Describe*`, and no pattern may cover one of those Logs Insights reads
   (so `logs:Describe*`, `logs:Get*` and `logs:*` are refused). The simulator compares resources
   literally, so a grant of `s3:PutObject` on one bucket is invisible against `*`; the scan
   catches it. `NotAction` is refused.
3. Trust: a GitHub OIDC statement must pin `aud` and a `sub` naming one repository.

Exit 0 = accepted, 1 = refused (the report says why), 2 = bad ARN or AWS error. The caller
needs `iam:SimulatePrincipalPolicy`, `iam:GetRole`, `iam:ListRolePolicies`,
`iam:GetRolePolicy`, `iam:ListAttachedRolePolicies`, `iam:GetPolicy`, `iam:GetPolicyVersion`.


### Role profiles

`--profile` says which role is being checked (`--aws-profile` is the caller's credentials):

- `dawnfix` (default): the error-log read role above.
- `fleet`: the agency board's per-client read role. Required (and the only grants allowed):
  `cloudwatch:DescribeAlarms`, `acm:ListCertificates`, `acm:DescribeCertificate`,
  `ce:GetCostAndUsage` — exactly what the board's collector calls (`fleet/infra/tests/test_verify_profile.py`
  holds the two lists equal). Any wildcard or other action fails the policy scan; log, metric
  and certificate-export actions must be denied; a cross-account trust must carry an exact
  `sts:ExternalId` condition. `--log-group` is ignored.

```sh
python infra/aws/verify_readonly.py arn:aws:iam::123456789012:role/fleet-read --profile fleet [--aws-profile admin]
```

- `parity`: the Parity metadata role (`parity/iam/parity-role.yaml`). Required and the only
  grants allowed: `ssm:DescribeParameters`, `secretsmanager:ListSecrets`,
  `secretsmanager:DescribeSecret`, `ecs:ListServices`, `ecs:DescribeServices`,
  `ecs:DescribeTaskDefinition`, `lambda:ListFunctions`, `sts:GetCallerIdentity`, and
  `cloudtrail:LookupEvents` (the template's opt-in; reported, not fatal, when denied).
  `ListFunctions` and `DescribeTaskDefinition` return plain environment values; a role deployed
  with `IncludeLambdaEnv=false` / `IncludeEcsEnv=false` is checked with `--no-lambda-env` /
  `--no-ecs-env`, which require `lambda:ListFunctions` / the three ECS reads to be denied.
- `receipt`: the Receipt role (`receipt/iam/receipt-role.yaml`): `ce:GetCostAndUsage` only.

For both, every value read (`ssm:GetParameter*`, `secretsmanager:GetSecretValue`,
`kms:Decrypt`, `lambda:GetFunction*`, ...) and every write must be denied, a wildcard grant fails
the policy scan, and the trust must be GitHub OIDC only, with a `StringEquals` sub of the
template's form: `repo:ORG/REPO` or the immutable `repo:ORG@ID/REPO@ID` (`SubjectPrefix`), then
`:ref:refs/heads/BRANCH` or `:environment:NAME` (Parity), `:environment:NAME` (Receipt).
`--expect-sub` requires one exact sub as well (`infra/tests/test_verify_readonly_parity_receipt.py`
checks each template's role against its profile):

```sh
python infra/aws/verify_readonly.py arn:aws:iam::123456789012:role/dawnfix-parity --profile parity \
  --expect-sub repo:example-org/example-app:ref:refs/heads/main [--aws-profile admin]
python infra/aws/verify_readonly.py arn:aws:iam::123456789012:role/dawnfix-receipt --profile receipt \
  --expect-sub repo:example-org/example-app:environment:dawnfix-receipt [--aws-profile admin]
```

An older `--profile <aws profile>` that is not a role profile name still works as
`--aws-profile`, with a note on stderr.

## Tests

No AWS account is touched; IAM is stubbed with botocore `Stubber`, and the template is
checked structurally with a CloudFormation-aware YAML loader (refs, conditions, `Fn::Sub`
variables, patterns, the exact action set, and that the template passes the verifier's scan).

```sh
core/.venv/bin/pytest -q infra/tests
```

`cfn-lint` and `aws cloudformation validate-template` have not been run on this template yet.
