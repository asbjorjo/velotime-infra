#!/usr/bin/env bash
# Rotate the DNS service principal's client secret (terraform/dns-identity).
#
# Run by .github/workflows/dns-secret-rotation.yml, signed in as the
# environment's rotation identity, which may only manage passwords of the
# applications it owns (the DNS application) and write one vault secret.
#
# The vault secret's keyId tag names the password it holds. The script adds a
# new password when that password is missing or older than ROTATION_DAYS (or
# when FORCE=true), writes it to the vault as a new version, and then removes
# passwords that have expired. It never removes a password that is still
# valid: each lives ROTATION_DAYS + GRACE_DAYS, so the cluster keeps a working
# one until External Secrets syncs the next (refresh interval 1h).
#
# Environment:
#   DNS_APP_OBJECT_ID   object ID of the DNS application (tofu output dns_app_object_id)
#   KEY_VAULT_NAME      vault name, e.g. velotime-production
#   SECRET_NAME         vault secret, default velotime-dns-azure-client-secret
#   ROTATION_DAYS       default 30
#   GRACE_DAYS          default 30
#   FORCE               true rotates now
#   DRY_RUN             true reports what would change and changes nothing
#
# Requires: az (signed in), jq, GNU date.

set -euo pipefail

: "${DNS_APP_OBJECT_ID:?set DNS_APP_OBJECT_ID}"
: "${KEY_VAULT_NAME:?set KEY_VAULT_NAME}"
SECRET_NAME="${SECRET_NAME:-velotime-dns-azure-client-secret}"
ROTATION_DAYS="${ROTATION_DAYS:-30}"
GRACE_DAYS="${GRACE_DAYS:-30}"
FORCE="${FORCE:-false}"
DRY_RUN="${DRY_RUN:-false}"

GRAPH="https://graph.microsoft.com/v1.0/applications/${DNS_APP_OBJECT_ID}"
DISPLAY_PREFIX="rotation"

log() { printf '%s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
epoch() { date -u -d "$1" +%s; }

[[ "$ROTATION_DAYS" =~ ^[0-9]+$ && "$ROTATION_DAYS" -ge 1 ]] || die "ROTATION_DAYS must be a positive integer"
[[ "$GRACE_DAYS" =~ ^[0-9]+$ && "$GRACE_DAYS" -ge 1 ]] || die "GRACE_DAYS must be a positive integer"

now=$(date -u +%s)
credentials=$(az rest --method get --url "${GRAPH}?\$select=passwordCredentials" --query passwordCredentials --output json)

current_key=$(az keyvault secret show --vault-name "$KEY_VAULT_NAME" --name "$SECRET_NAME" \
  --query "tags.keyId" --output tsv 2>/dev/null || true)
current=$(jq -c --arg key "$current_key" '[.[] | select(.keyId == $key)] | first // empty' <<<"$credentials")

reason=""
if [ "$FORCE" = "true" ]; then
  reason="forced"
elif [ -z "$current_key" ]; then
  reason="the vault secret names no password yet"
elif [ -z "$current" ]; then
  reason="the vault's password ${current_key} no longer exists"
else
  started=$(epoch "$(jq -r '.startDateTime' <<<"$current")")
  ends=$(epoch "$(jq -r '.endDateTime' <<<"$current")")
  age_days=$(( (now - started) / 86400 ))
  if [ "$age_days" -ge "$ROTATION_DAYS" ]; then
    reason="password ${current_key} is ${age_days} days old"
  elif [ $(( ends - now )) -lt $(( GRACE_DAYS * 86400 )) ]; then
    reason="password ${current_key} expires within ${GRACE_DAYS} days"
  fi
fi

if [ -n "$reason" ]; then
  end=$(date -u -d "@$(( now + (ROTATION_DAYS + GRACE_DAYS) * 86400 ))" +%Y-%m-%dT%H:%M:%SZ)
  log "Rotating: ${reason}. New password valid until ${end}."
  if [ "$DRY_RUN" != "true" ]; then
    body=$(jq -n --arg name "${DISPLAY_PREFIX} $(date -u +%Y-%m-%d)" --arg end "$end" \
      '{passwordCredential: {displayName: $name, endDateTime: $end}}')
    created=$(az rest --method post --url "${GRAPH}/addPassword" --body "$body" --output json)
    key_id=$(jq -r '.keyId' <<<"$created")
    secret=$(jq -r '.secretText' <<<"$created")
    unset created
    [ -n "$secret" ] && [ "$secret" != "null" ] || die "Graph returned no secret text"
    if [ -n "${GITHUB_ACTIONS:-}" ]; then echo "::add-mask::${secret}"; fi
    # The value goes through stdin, never the command line.
    printf '%s' "$secret" | az keyvault secret set --vault-name "$KEY_VAULT_NAME" --name "$SECRET_NAME" \
      --file /dev/stdin --encoding utf-8 --expires "$end" --tags "keyId=${key_id}" managedBy=dns-secret-rotation \
      --output none
    unset secret
    log "Wrote password ${key_id} to ${KEY_VAULT_NAME}/${SECRET_NAME}."
    credentials=$(az rest --method get --url "${GRAPH}?\$select=passwordCredentials" --query passwordCredentials --output json)
  fi
else
  log "No rotation due: password ${current_key} is current."
fi

# Expired passwords only; anything still valid may be what the cluster uses right now.
jq -r --argjson now "$now" '.[] | select((.endDateTime | sub("\\.[0-9]+"; "") | fromdateiso8601) < $now) | .keyId' \
  <<<"$credentials" | while read -r expired; do
  [ -n "$expired" ] || continue
  log "Removing expired password ${expired}."
  if [ "$DRY_RUN" != "true" ]; then
    az rest --method post --url "${GRAPH}/removePassword" --body "$(jq -n --arg key "$expired" '{keyId: $key}')" --output none
  fi
done
