#!/usr/bin/env bash
# Bootstrap the OpenTofu state storage on UpCloud Managed Object Storage.
#
# Creates (or reuses) one Object Storage service for infrastructure state,
# and per environment: a bucket, a user limited to that bucket by an inline
# policy, and an access key. It then writes the backend variables and the
# access key to that environment in GitHub with the gh CLI.
#
# See "State storage bootstrap" in README.md before running it.
#
# Usage:
#   scripts/bootstrap-state-storage.sh [options] <environment>...
#
# Options:
#   --service NAME      Object Storage service name (default: velotime-infra-state)
#   --region REGION     Object Storage region (default: europe-1)
#   --repo OWNER/REPO   GitHub repository (default: the gh default for this checkout)
#   --rotate-key        Create a new access key even if the user has one, store it,
#                       then delete the user's older keys
#   --skip-github       Do not write GitHub variables or secrets; print the key once instead
#   --allow-empty-state Write GitHub settings even when the bucket has no state yet
#                       (only for an environment that has never been applied);
#                       bucket access is still verified
#   -h, --help          Show this help
#
# Environment:
#   UPCLOUD_TOKEN       UpCloud API token with Object Storage permissions (required)
#
# Requires: upctl, curl, jq, aws, gh (unless --skip-github).

set -euo pipefail

SERVICE="velotime-infra-state"
REGION="europe-1"
REPO=""
ROTATE=false
SKIP_GITHUB=false
ALLOW_EMPTY_STATE=false
STATE_KEYS=("velotime-infra/terraform.tfstate" "velotime-infra/flux-bootstrap.tfstate")
API="https://api.upcloud.com/1.3/object-storage-2"

usage() { sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }
log() { printf '==> %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

ENVIRONMENTS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --service) SERVICE="$2"; shift 2 ;;
    --region) REGION="$2"; shift 2 ;;
    --repo) REPO="$2"; shift 2 ;;
    --rotate-key) ROTATE=true; shift ;;
    --skip-github) SKIP_GITHUB=true; shift ;;
    --allow-empty-state) ALLOW_EMPTY_STATE=true; shift ;;
    -h|--help) usage 0 ;;
    -*) die "unknown option $1" ;;
    *) ENVIRONMENTS+=("$1"); shift ;;
  esac
done

[ ${#ENVIRONMENTS[@]} -gt 0 ] || usage 1
[ -n "${UPCLOUD_TOKEN:-}" ] || die "UPCLOUD_TOKEN is not set"
for tool in upctl curl jq; do command -v "$tool" >/dev/null || die "$tool is not installed"; done
if [ "$SKIP_GITHUB" = false ]; then
  command -v gh >/dev/null || die "gh is not installed"
  if [ -z "$REPO" ]; then
    REPO="$(gh repo view --json nameWithOwner --jq .nameWithOwner)"
  fi
fi
command -v aws >/dev/null || die "aws CLI is needed to verify bucket access"
for env in "${ENVIRONMENTS[@]}"; do
  [[ "$env" =~ ^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$ ]] || die "'$env' is not a valid bucket name"
  if [ "$SKIP_GITHUB" = false ]; then
    # Never create or update environments here: that could reset protection rules.
    gh api "repos/$REPO/environments/$env" >/dev/null 2>&1 \
      || die "GitHub environment '$env' does not exist in $REPO; create it first"
  fi
done

# REST call for what upctl does not cover (inline user policies).
api() {
  local method="$1" path="$2" body="${3:-}"
  local args=(--silent --show-error --fail-with-body -X "$method"
    -H "Authorization: Bearer $UPCLOUD_TOKEN" -H "Content-Type: application/json")
  [ -n "$body" ] && args+=(--data "$body")
  curl "${args[@]}" "$API/$path"
}

# --- Service ---------------------------------------------------------------
service_json="$(upctl object-storage list -o json | jq -c --arg n "$SERVICE" '[.[] | select(.name == $n)] | first // empty')"
if [ -z "$service_json" ]; then
  log "Creating Object Storage service $SERVICE in $REGION"
  upctl object-storage create --name "$SERVICE" --region "$REGION" \
    --network "type=public,name=${SERVICE}-public,family=IPv4" \
    --label managedBy=bootstrap-state-storage --label project=velotime-infra \
    --wait >/dev/null
  service_json="$(upctl object-storage list -o json | jq -c --arg n "$SERVICE" '[.[] | select(.name == $n)] | first // empty')"
  [ -n "$service_json" ] || die "service $SERVICE was not found after creation"
else
  log "Reusing Object Storage service $SERVICE"
fi
SERVICE_UUID="$(jq -r .uuid <<<"$service_json")"
SERVICE_REGION="$(jq -r .region <<<"$service_json")"
ENDPOINT_HOST="$(upctl object-storage show "$SERVICE_UUID" -o json \
  | jq -r '[.endpoints[] | select(.type == "public") | .domain_name] | first // empty')"
[ -n "$ENDPOINT_HOST" ] || die "service $SERVICE has no public endpoint"
ENDPOINT="https://$ENDPOINT_HOST"
log "Service $SERVICE_UUID, endpoint $ENDPOINT, region $SERVICE_REGION"

existing_buckets="$(upctl object-storage bucket list "$SERVICE_UUID" -o json | jq -r '.[] | select(.deleted != true) | .name')"
existing_users="$(upctl object-storage user list "$SERVICE_UUID" -o json | jq -r '.[].username')"

has_line() { grep -qxF "$1" <<<"$2"; }
drop_key() {
  upctl object-storage access-key delete "$SERVICE_UUID" --username "$1" --access-key-id "$2" >/dev/null \
    && log "unused access key $2 deleted"
}

for env in "${ENVIRONMENTS[@]}"; do
  bucket="$env"
  user="velotime-infra-${env}"
  policy="velotime-infra-${env}-state"
  log "[$env] bucket $bucket, user $user"

  # --- Bucket --------------------------------------------------------------
  if has_line "$bucket" "$existing_buckets"; then
    log "[$env] bucket exists"
  else
    upctl object-storage bucket create "$SERVICE_UUID" --name "$bucket" >/dev/null
    log "[$env] bucket created"
  fi

  # --- User ----------------------------------------------------------------
  if has_line "$user" "$existing_users"; then
    log "[$env] user exists"
  else
    upctl object-storage user create "$SERVICE_UUID" --username "$user" >/dev/null
    log "[$env] user created"
  fi

  # --- Policy: read/write this bucket only ---------------------------------
  document="$(jq -cn --arg b "$bucket" '{
    Version: "2012-10-17",
    Statement: [
      {Sid: "ListStateBucket", Effect: "Allow",
       Action: ["s3:ListBucket", "s3:GetBucketLocation", "s3:GetBucketVersioning"],
       Resource: ["arn:aws:s3:::\($b)"]},
      {Sid: "ReadWriteState", Effect: "Allow",
       Action: ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
       Resource: ["arn:aws:s3:::\($b)/*"]}
    ]}')"
  # Replace the inline policy so a rerun applies the current document.
  api DELETE "$SERVICE_UUID/users/$user/inline-policies/$policy" >/dev/null 2>&1 || true
  api POST "$SERVICE_UUID/users/$user/inline-policies" \
    "$(jq -cn --arg n "$policy" --arg d "$document" '{name: $n, document: $d}')" >/dev/null
  log "[$env] inline policy $policy set"

  # --- Access key ----------------------------------------------------------
  old_keys="$(upctl object-storage access-key list "$SERVICE_UUID" --username "$user" -o json | jq -r '.[].access_key_id')"
  if [ -n "$old_keys" ] && [ "$ROTATE" = false ]; then
    log "[$env] user already has an access key; leaving it and GitHub untouched (use --rotate-key to verify access with a new key and update GitHub)"
    continue
  fi
  key_json="$(upctl object-storage access-key create "$SERVICE_UUID" --username "$user" -o json)"
  key_id="$(jq -r .access_key_id <<<"$key_json")"
  key_secret="$(jq -r '.secret_access_key // empty' <<<"$key_json")"
  [ -n "$key_id" ] && [ -n "$key_secret" ] || die "[$env] access key creation returned no secret"
  log "[$env] access key $key_id created"

  # --- Access and state checks ---------------------------------------------
  # Verify the policy with the new key before printing it or storing it in
  # GitHub. New keys can take a moment before S3 accepts them.
  found=""
  for attempt in 1 2 3 4 5 6; do
    if listing="$(AWS_ACCESS_KEY_ID="$key_id" AWS_SECRET_ACCESS_KEY="$key_secret" \
        aws s3api list-objects-v2 --endpoint-url "$ENDPOINT" --region "$SERVICE_REGION" \
        --bucket "$bucket" --query 'Contents[].Key' --output text 2>/dev/null)"; then
      found="checked"; break
    fi
    sleep $((attempt * 5))
  done
  if [ -z "$found" ]; then
    drop_key "$user" "$key_id"
    die "[$env] new key cannot list bucket $bucket; check the access key and inline policy. GitHub was not changed."
  fi
  log "[$env] bucket access verified"
  if [ "$SKIP_GITHUB" = false ] && [ "$ALLOW_EMPTY_STATE" = false ]; then
    for state_key in "${STATE_KEYS[@]}"; do
      if ! grep -qwF "$state_key" <<<"$listing"; then
        drop_key "$user" "$key_id"
        die "[$env] bucket $bucket has no $state_key. Copy the current state in first (README), or pass --allow-empty-state for a never-applied environment. GitHub was not changed."
      fi
    done
    log "[$env] state found in bucket"
  fi

  # --- GitHub --------------------------------------------------------------
  if [ "$SKIP_GITHUB" = true ]; then
    printf '%s\n' "[$env] BACKEND_ENDPOINT=$ENDPOINT BACKEND_REGION=$SERVICE_REGION" \
      "[$env] UPCLOUD_S3_ACCESS_KEY_ID=$key_id" \
      "[$env] UPCLOUD_S3_SECRET_ACCESS_KEY=$key_secret (shown once)"
  else
    gh variable set BACKEND_ENDPOINT --repo "$REPO" --env "$env" --body "$ENDPOINT"
    gh variable set BACKEND_REGION --repo "$REPO" --env "$env" --body "$SERVICE_REGION"
    gh secret set UPCLOUD_S3_ACCESS_KEY_ID --repo "$REPO" --env "$env" --body "$key_id"
    printf '%s' "$key_secret" | gh secret set UPCLOUD_S3_SECRET_ACCESS_KEY --repo "$REPO" --env "$env"
    log "[$env] GitHub environment $env updated in $REPO"
  fi
  unset key_secret

  # --- Retire older keys after the new one is stored ------------------------
  for old in $old_keys; do
    drop_key "$user" "$old"
  done
done

log "Done"
