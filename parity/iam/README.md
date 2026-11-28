# IAM for parity

| File | Attach to | Needed for |
|---|---|---|
| `parity-read-only-policy.json` | the role parity runs as, in every environment's account | `diff`, `check`, `inventory` (metadata only); `cloudtrail:LookupEvents` is used only with `--cloudtrail` and can be dropped |
| `parity-hash-mode-addon.json` | same role, only if you use `--compare-hashes` | reads values to hash them in memory; scope `Resource` to your prefixes |
| `github-oidc-trust-policy.json` | trust policy of that role | GitHub Actions OIDC; replace `ACCOUNT_ID`, `OWNER/REPO` (the whole `repo:OWNER/REPO` with the `sub_claim_prefix` for the immutable subject, below) |
| `parity-role.yaml` | CloudFormation: the role with that trust and the metadata policy | `SubjectPrefix`, `CreateOIDCProvider` / `ExistingOIDCProviderArn` |

The metadata policy grants no value-reading action: with it alone, parity physically
cannot read an SSM parameter value or a Secrets Manager secret. `ecs:DescribeTaskDefinition`
and `lambda:ListFunctions` are different: AWS returns the plain environment values of task
definitions and Lambda functions with the metadata, whatever the caller asks. Parity looks at
them in memory (is it a reference, does it look like a literal secret) and drops them: never
stored, printed or sent. With `--compare-hashes` it keeps only a salted digest.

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
  --expect-sub repo:OWNER/REPO:ref:refs/heads/main
```

It refuses the role unless it grants exactly `parity-read-only-policy.json` (no value read such
as `ssm:GetParameter*`, `secretsmanager:GetSecretValue` or `kms:Decrypt`, no write) and trusts
only GitHub OIDC with that sub (the `SubjectPrefix` form for the immutable subject).
