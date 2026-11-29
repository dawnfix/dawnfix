# GCP: Workload Identity Federation for Dawnfix

`setup-wif.sh` lets the dawnfix workflow of one GitHub repository read Cloud Logging in
one project, with no service account and no key file.

```sh
infra/gcp/setup-wif.sh --dry-run --branch main my-project-id example-org/my-app   # print only
infra/gcp/setup-wif.sh --branch main my-project-id example-org/my-app             # run
```

Arguments: `PROJECT_ID GITHUB_REPO [POOL=dawnfix] [PROVIDER=github]`. Options:
`--dry-run` (echo every gcloud command, run none), `--branch B` (the branch whose runs may
authenticate; default: the repository's default branch from `gh`, else `main`, as the AWS
role), `--repo-id N --owner-id N` (the repository's and owner's numeric ids; default: looked up
with `gh api repos/ORG/REPO --jq '.id, .owner.id'`), `--with-monitoring` (also grant
`roles/monitoring.viewer`).

What it does, in order:

1. Enables `iam`, `iamcredentials`, `sts` and `logging` APIs.
2. Creates the workload identity pool, or reuses it.
3. Creates the OIDC provider for `https://token.actions.githubusercontent.com`, or updates the
   existing one so the settings below are always re-applied:
   - mapping `google.subject=assertion.sub, attribute.repository=assertion.repository,
     attribute.repository_id=assertion.repository_id,
     attribute.repository_owner_id=assertion.repository_owner_id, attribute.ref=assertion.ref`
   - condition `assertion.repository_id=='ID' && assertion.repository_owner_id=='OWNER_ID' &&
     assertion.ref=='refs/heads/BRANCH'` (since 0.7.0). Tokens from every other repository,
     branch, tag or pull request are rejected at the provider, and the ids do not change when a
     repository is renamed or its old name is registered by someone else.
4. Grants `roles/logging.viewer` (and optionally `roles/monitoring.viewer`) to
   `principalSet://iam.googleapis.com/projects/NUMBER/locations/global/workloadIdentityPools/POOL/attribute.repository_id/ID`.
5. Prints the provider resource name for the repo variable `DAWNFIX_GCP_WIF_PROVIDER`.

Roles it never grants: `roles/logging.privateLogViewer` (data access audit logs, which can
hold request payloads), `roles/logging.admin`, anything with write access.

Re-running is safe: describe-before-create for the pool and provider, and
`add-iam-policy-binding` is a no-op for an existing binding. It does not remove bindings or
providers it no longer wants; delete the pool to undo everything:

```sh
gcloud iam workload-identity-pools delete dawnfix --project=my-project-id --location=global
```

Notes:

- The caller needs `roles/iam.workloadIdentityPoolAdmin`, `roles/resourcemanager.projectIamAdmin`
  and `roles/serviceusage.serviceUsageAdmin` (or Owner) on the project.
- A deleted pool keeps its id for 30 days; pick another `POOL` if you recreate within that time.
- Set up with 0.6.x or earlier? Re-run the script: it re-applies the id and branch condition to
  the provider. The old binding on `attribute.repository/ORG/REPO` then matches nothing the
  provider lets through; remove it with `gcloud projects remove-iam-policy-binding` if you like.
- `--dry-run` cannot look up the project number, so the printed resource names show
  `PROJECT_NUMBER`.
- Checked with `shellcheck` 0.11.0 (clean) and dry runs; it has not been run against a real project.

## Bitbucket Pipelines

`setup-wif-bitbucket.sh` does the same for the `dawnfix read` step of one Bitbucket repository:

```sh
infra/gcp/setup-wif-bitbucket.sh --dry-run --branch main my-workspace <workspace uuid> '{<repository uuid>}' my-project-id
```

Arguments: `WORKSPACE WORKSPACE_UUID REPOSITORY_UUID PROJECT_ID [POOL=dawnfix] [PROVIDER=bitbucket]`.
The issuer is `https://api.bitbucket.org/2.0/workspaces/<workspace>/pipelines-config/identity/oidc`,
the allowed audience `ari:cloud:bitbucket::workspace/<uuid>`; the mapping takes `repositoryUuid`,
`branchName` and `workspaceUuid` from the token, and the condition requires the repository UUID and
the branch (default `main`). The role is granted to
`principalSet://.../attribute.repository_uuid/{<repository uuid>}`. The provider name goes in the
repository variable `DAWNFIX_GCP_WIF_PROVIDER` (not secret).
