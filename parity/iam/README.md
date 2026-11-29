# IAM for parity

| File | Attach to | Needed for |
|---|---|---|
| `parity-read-only-policy.json` | the role parity runs as, in every environment's account | `diff`, `check`, `inventory` (metadata only); `cloudtrail:LookupEvents` is used only with `--cloudtrail` and can be dropped |
| `parity-hash-mode-addon.json` | same role, only if you use `--compare-hashes` | reads values to hash them in memory; scope `Resource` to your prefixes |
| `github-oidc-trust-policy.json` | trust policy of that role | GitHub Actions OIDC; replace `ACCOUNT_ID`, `OWNER/REPO` (the whole `repo:OWNER/REPO` with the `sub_claim_prefix` for the immutable subject, below) |
| `parity-role.yaml` | CloudFormation: the role with that trust and the metadata policy | `SubjectPrefix`, `CreateOIDCProvider` / `ExistingOIDCProviderArn`, `IncludeLambdaEnv` / `IncludeEcsEnv` |
| `parity-role-gitlab.yaml` | CloudFormation: the same policy, trusting GitLab OIDC (`templates/gitlab/dawnfix-parity.gitlab-ci.yml`) | `ProjectPath`, `Branch` (exact `project_path:...:ref_type:branch:ref:...`); `IncludeLambdaEnv` / `IncludeEcsEnv` default `false` |
| `parity-role-bitbucket.yaml` | CloudFormation: the same policy, trusting one Bitbucket workspace's OIDC (`templates/bitbucket/bitbucket-pipelines-parity.yml`) | `Workspace`, `WorkspaceUuid`, `RepositoryUuid`, `EnvironmentUuid` (required); `IncludeLambdaEnv` / `IncludeEcsEnv` default `false` |

The metadata policy grants no value-reading action: with it alone, parity physically
cannot read an SSM parameter value or a Secrets Manager secret. `ecs:DescribeTaskDefinition`
and `lambda:ListFunctions` are different: AWS returns the plain environment values of task
definitions and Lambda functions with the metadata, whatever the caller asks. Parity looks at
them in memory (is it a reference, does it look like a literal secret) and drops them: never
stored, printed or sent. With `--compare-hashes` it keeps only a salted digest.

## Shared or production accounts: Lambda and ECS env values

IAM cannot filter the values out of `lambda:ListFunctions` or `ecs:DescribeTaskDefinition`.
Parity reports names only, but anyone who can assume the role can read every Lambda function's
and task definition's plain environment values, including any secret someone left in one (a
literal AWS secret key in a production Lambda, say). If that is not acceptable in an account,
leave the sources out of its role:

```sh
aws cloudformation deploy --template-file parity-role.yaml ... \
  --parameter-overrides ... IncludeLambdaEnv=false IncludeEcsEnv=false
```

`IncludeLambdaEnv=false` drops `lambda:ListFunctions`; `IncludeEcsEnv=false` drops
`ecs:ListServices`, `ecs:DescribeServices` and `ecs:DescribeTaskDefinition`. Both default to
`true` (the role of 0.5.3 and earlier). Then set `skip: [lambda]` / `skip: [ecs]` on that
environment in `.parity.yml`: parity does not call them, does not report the other side's
functions or services as missing, and says in the report what it did not compare. You lose
the drift and literal-secret checks for those sources in that account. With the JSON policy,
remove the `ParityLambda` / `ParityEcs` statement instead.

Cross-account (dev and prod in different accounts): give the CI role
`sts:AssumeRole` on each environment's parity role and set `role_arn` per environment
in `.parity.yml`.

Every API call the code can make is listed in `src/dawnfix_parity/aws.py`
(`READ_ONLY_OPERATIONS`); the client refuses anything else before the request is built.
`tests/test_guard.py` checks that these JSON files and that list agree.

## Trust: default branch only

`github-oidc-trust-policy.json` trusts exactly `repo:OWNER/REPO:ref:refs/heads/main`
(StringEquals). Do not add `repo:OWNER/REPO:pull_request` or wildcards: a pull request
can change the workflow it runs, so a PR-assumable role is a role anyone with push
access to a branch can use. Never attach `parity-hash-mode-addon.json` to a role that
PR tokens can assume. For tighter control, bind the job to a protected GitHub
Environment and trust `repo:OWNER/REPO:environment:<name>` instead (`Environment=` with
`parity-role.yaml`).

## GitLab and Bitbucket

`parity-role-gitlab.yaml` trusts one gitlab.com project on one branch, exactly
(`project_path:GROUP/PROJECT:ref_type:branch:ref:main`, StringEquals): keep that branch
protected. `parity-role-bitbucket.yaml` trusts only steps in ONE deployment environment of one
repository (`{REPO-UUID}:{ENV-UUID}:*`): Bitbucket's token names no branch, so a trust for the
whole repository would let any branch's or pull request's pipeline assume the role. Use the
environment `dawnfix-parity` the template's step runs in, and restrict it to your main branch
(Repository settings > Deployments > Deployment permissions, Bitbucket Premium). Without that
setting, anyone with write access can still run a branch pipeline in the environment.

Both default `IncludeLambdaEnv` and `IncludeEcsEnv` to `false` (the GitHub role defaults them to
`true`): set them to `true` only where whoever can run the pipeline may read those values, and
check the role with `--no-lambda-env` / `--no-ecs-env` when they are off.
`verify_readonly.py --profile parity` accepts these two trusts in exactly these forms and
refuses any other (a repository-wide Bitbucket subject included).

## GitHub's immutable OIDC subject

If `gh api repos/OWNER/REPO/actions/oidc/customization/sub` shows
`"use_immutable_subject": true`, the repository's tokens say `repo:OWNER@ID/REPO@ID:...`, which
`repo:OWNER/REPO:...` never matches. Deploy `parity-role.yaml` with
`SubjectPrefix=<its sub_claim_prefix>`, or put that prefix in place of `repo:OWNER/REPO` in
`github-oidc-trust-policy.json`. A subject customized with `include_claim_keys` needs a trust
condition written by hand.

## Check the role

With admin credentials (not the role's), from the public repo:

```sh
python infra/aws/verify_readonly.py arn:aws:iam::123456789012:role/dawnfix-parity --profile parity \
  --expect-sub repo:OWNER/REPO:ref:refs/heads/main [--no-lambda-env] [--no-ecs-env]
```

It refuses the role unless it grants exactly `parity-read-only-policy.json` (no value read such
as `ssm:GetParameter*`, `secretsmanager:GetSecretValue` or `kms:Decrypt`, no write) and trusts
only GitHub OIDC with that sub (the `SubjectPrefix` form for the immutable subject).
`--no-lambda-env` / `--no-ecs-env` check a role deployed with `IncludeLambdaEnv=false` /
`IncludeEcsEnv=false`: those reads must then be denied.
