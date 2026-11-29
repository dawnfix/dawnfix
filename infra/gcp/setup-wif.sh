#!/usr/bin/env bash
# Dawnfix: let one GitHub repository read Cloud Logging in one GCP project through
# Workload Identity Federation. No service account, no keys.
#
#   infra/gcp/setup-wif.sh [--dry-run] [--branch main] [--repo-id N --owner-id N] \
#       [--with-monitoring] PROJECT_ID GITHUB_REPO [POOL] [PROVIDER]
#
#   PROJECT_ID     GCP project whose logs Dawnfix reads
#   GITHUB_REPO    org/repo allowed to authenticate
#   POOL           workload identity pool id (default: dawnfix)
#   PROVIDER       OIDC provider id in that pool (default: github)
#   --dry-run      print the gcloud commands, run nothing
#   --branch B     the branch whose runs may authenticate (default: the repo's default branch
#                  from gh, else main); tokens from any other ref are refused
#   --repo-id N, --owner-id N  the repository's and owner's immutable numeric ids (default:
#                  looked up with gh api repos/ORG/REPO); the trust is keyed on these, not on
#                  the name, so a renamed or re-registered repo name cannot authenticate
#   --with-monitoring  also grant roles/monitoring.viewer
#
# Grants roles/logging.viewer only. Never roles/logging.privateLogViewer (data access audit
# logs) and never roles/logging.admin. Safe to re-run: existing pool and provider are
# reused, and the provider's condition and mapping are re-applied.
set -euo pipefail

usage() { sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }

DRY_RUN=0
BRANCH=""
REPO_ID=""
OWNER_ID=""
MONITORING=0
ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --branch) shift; BRANCH="${1:-}"; [ -n "$BRANCH" ] || usage ;;
    --branch=*) BRANCH="${1#--branch=}" ;;
    --repo-id) shift; REPO_ID="${1:-}"; [ -n "$REPO_ID" ] || usage ;;
    --repo-id=*) REPO_ID="${1#--repo-id=}" ;;
    --owner-id) shift; OWNER_ID="${1:-}"; [ -n "$OWNER_ID" ] || usage ;;
    --owner-id=*) OWNER_ID="${1#--owner-id=}" ;;
    --with-monitoring) MONITORING=1 ;;
    -h|--help) usage ;;
    -*) echo "unknown option: $1" >&2; usage ;;
    *) ARGS+=("$1") ;;
  esac
  shift
done
[ "${#ARGS[@]}" -ge 2 ] && [ "${#ARGS[@]}" -le 4 ] || usage

PROJECT_ID="${ARGS[0]}"
GITHUB_REPO="${ARGS[1]}"
POOL="${ARGS[2]:-dawnfix}"
PROVIDER="${ARGS[3]:-github}"

[[ "$PROJECT_ID" =~ ^[a-z][a-z0-9-]{4,28}[a-z0-9]$ ]] || { echo "bad PROJECT_ID: $PROJECT_ID" >&2; exit 2; }
[[ "$GITHUB_REPO" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}$ ]] || { echo "GITHUB_REPO must be org/repo: $GITHUB_REPO" >&2; exit 2; }
[[ "$POOL" =~ ^[a-z0-9-]{4,32}$ ]] || { echo "bad POOL id: $POOL" >&2; exit 2; }
[[ "$PROVIDER" =~ ^[a-z0-9-]{4,32}$ ]] || { echo "bad PROVIDER id: $PROVIDER" >&2; exit 2; }
# The default branch and the immutable ids, from gh when they are not given (read-only calls).
gh_repo() {
  command -v gh >/dev/null 2>&1 && gh api "repos/${GITHUB_REPO}" --jq "$1" 2>/dev/null
}
if [ -z "$BRANCH" ]; then
  BRANCH="$(gh_repo .default_branch || true)"
  BRANCH="${BRANCH:-main}"
fi
[[ "$BRANCH" =~ ^[A-Za-z0-9_./-]{1,255}$ ]] || { echo "bad branch: $BRANCH" >&2; exit 2; }
if [ -z "$REPO_ID" ] || [ -z "$OWNER_ID" ]; then
  IDS="$(gh_repo '"\(.id) \(.owner.id)"' || true)"
  [ -n "$REPO_ID" ] || REPO_ID="${IDS%% *}"
  [ -n "$OWNER_ID" ] || OWNER_ID="${IDS##* }"
fi
if [ -z "$REPO_ID" ] || [ -z "$OWNER_ID" ]; then
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "# dry run: the ids come from gh api repos/${GITHUB_REPO} --jq '.id, .owner.id' (or --repo-id / --owner-id)"
    REPO_ID="${REPO_ID:-REPOSITORY_ID}"
    OWNER_ID="${OWNER_ID:-OWNER_ID}"
  else
    echo "could not look up the repository ids with gh; pass --repo-id and --owner-id" \
      "(gh api repos/${GITHUB_REPO} --jq '.id, .owner.id')" >&2
    exit 2
  fi
fi
if [ "$DRY_RUN" -eq 0 ] || [ "$REPO_ID" != REPOSITORY_ID ]; then
  [[ "$REPO_ID" =~ ^[0-9]{1,20}$ ]] || { echo "bad --repo-id: $REPO_ID" >&2; exit 2; }
fi
if [ "$DRY_RUN" -eq 0 ] || [ "$OWNER_ID" != OWNER_ID ]; then
  [[ "$OWNER_ID" =~ ^[0-9]{1,20}$ ]] || { echo "bad --owner-id: $OWNER_ID" >&2; exit 2; }
fi

ISSUER="https://token.actions.githubusercontent.com"
MAPPING="google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.repository_id=assertion.repository_id,attribute.repository_owner_id=assertion.repository_owner_id,attribute.ref=assertion.ref"
# Keyed on the immutable ids (a rename, or someone re-registering the name, cannot match) and
# the one branch (no other branch, tag or pull request run of the repo).
CONDITION="assertion.repository_id=='${REPO_ID}' && assertion.repository_owner_id=='${OWNER_ID}' && assertion.ref=='refs/heads/${BRANCH}'"
echo "# trusting ${GITHUB_REPO} (repository_id ${REPO_ID}, repository_owner_id ${OWNER_ID}) on refs/heads/${BRANCH}"

# Print a command, shell-quoted; run it unless --dry-run.
run() {
  printf '+'; printf ' %q' "$@"; printf '\n'
  if [ "$DRY_RUN" -eq 0 ]; then "$@"; fi
}

# Is this resource already there? Always false in a dry run (nothing is called).
exists() {
  [ "$DRY_RUN" -eq 0 ] && "$@" >/dev/null 2>&1
}

if [ "$DRY_RUN" -eq 0 ]; then
  command -v gcloud >/dev/null || { echo "gcloud not found" >&2; exit 1; }
  PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
else
  echo "# dry run: nothing is executed; PROJECT_NUMBER is looked up with"
  echo "#   gcloud projects describe $PROJECT_ID --format='value(projectNumber)'"
  PROJECT_NUMBER="PROJECT_NUMBER"
fi

run gcloud services enable iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com \
  logging.googleapis.com --project="$PROJECT_ID"

if exists gcloud iam workload-identity-pools describe "$POOL" --project="$PROJECT_ID" --location=global; then
  echo "pool $POOL exists; reusing it"
else
  run gcloud iam workload-identity-pools create "$POOL" --project="$PROJECT_ID" --location=global \
    --display-name="Dawnfix" --description="GitHub Actions for dawnfix (read-only logs)"
fi

if exists gcloud iam workload-identity-pools providers describe "$PROVIDER" --project="$PROJECT_ID" \
    --location=global --workload-identity-pool="$POOL"; then
  echo "provider $PROVIDER exists; re-applying issuer, mapping and condition"
  run gcloud iam workload-identity-pools providers update-oidc "$PROVIDER" --project="$PROJECT_ID" \
    --location=global --workload-identity-pool="$POOL" --issuer-uri="$ISSUER" \
    --attribute-mapping="$MAPPING" --attribute-condition="$CONDITION"
else
  run gcloud iam workload-identity-pools providers create-oidc "$PROVIDER" --project="$PROJECT_ID" \
    --location=global --workload-identity-pool="$POOL" --display-name="GitHub Actions" \
    --issuer-uri="$ISSUER" --attribute-mapping="$MAPPING" --attribute-condition="$CONDITION"
fi

MEMBER="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL}/attribute.repository_id/${REPO_ID}"
ROLES=(roles/logging.viewer)
if [ "$MONITORING" -eq 1 ]; then ROLES+=(roles/monitoring.viewer); fi
for role in "${ROLES[@]}"; do
  # add-iam-policy-binding is a no-op when the binding already exists.
  run gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="$MEMBER" --role="$role" \
    --condition=None --quiet
done

PROVIDER_NAME="projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL}/providers/${PROVIDER}"
echo
echo "Done. Set this repository variable on ${GITHUB_REPO}:"
echo "  DAWNFIX_GCP_WIF_PROVIDER=${PROVIDER_NAME}"
echo "e.g. gh variable set DAWNFIX_GCP_WIF_PROVIDER --repo ${GITHUB_REPO} --body '${PROVIDER_NAME}'"
