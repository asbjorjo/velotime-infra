#!/usr/bin/env bash
# Export the Key Vault secrets that OpenTofu does not manage.
#
# Operator-managed secrets (external-dns credentials, metrics credentials,
# social login secrets, development's hand-set Service Bus strings, ...) live
# only in the vault. This script backs them up: it lists every enabled secret
# in each environment's vault, drops the ones terraform/keyvault writes, and
# writes the rest, with values, as JSON.
#
# The managed set is read from terraform/keyvault/main.tf: literal names of
# azurerm_key_vault_secret resources, names that come from a random_password
# for_each set, and count-guarded secrets resolved through terraform/main.tf
# and terraform/environments/<environment>.tfvars. The vault name comes from
# the environment's ClusterSecretStore patch.
#
# THE OUTPUT IS PLAINTEXT SECRETS. Write it outside this repository (the
# script refuses paths inside it), keep it somewhere encrypted, and delete it
# when you are done. Never commit it.
#
# Usage:
#   scripts/export-unmanaged-keyvault-secrets.sh [options] [environment...]
#
# Environments default to every terraform/environments/*.tfvars
# (development and production).
#
# Options:
#   -o, --output FILE   Write the JSON here (created mode 600; must not exist
#                       and must be outside this repository). Default: stdout.
#   --names-only        List unmanaged secret names, without values
#   --list-managed      Print the Terraform-managed names per environment
#                       and exit (no Azure access needed)
#   --vault NAME        Vault name override (only with one environment)
#   -h, --help          Show this help
#
# Output: a JSON array of {environment, vault, name, contentType, tags,
# referencedInRepo, value}. referencedInRepo is true when an ExternalSecret
# or another manifest in this repository reads the secret by name.
#
# Restore one secret (value through stdin, never on the command line):
#   jq -j '.[] | select(.environment=="development" and .name=="NAME") | .value' FILE \
#     | az keyvault secret set --vault-name VAULT --name NAME --file /dev/stdin
#
# Requires: az (signed in with Key Vault Secrets User or Officer on the
# vaults), jq, awk.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KEYVAULT_TF="$ROOT/terraform/keyvault/main.tf"
ROOT_TF="$ROOT/terraform/main.tf"
ROOT_VARS="$ROOT/terraform/vars.tf"

OUTPUT=""
NAMES_ONLY=false
LIST_MANAGED=false
VAULT_OVERRIDE=""

usage() { sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }
log() { printf '==> %s\n' "$*" >&2; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

ENVIRONMENTS=()
while [ $# -gt 0 ]; do
  case "$1" in
    -o|--output) [ $# -ge 2 ] || die "$1 needs a value"; OUTPUT="$2"; shift 2 ;;
    --names-only) NAMES_ONLY=true; shift ;;
    --list-managed) LIST_MANAGED=true; shift ;;
    --vault) [ $# -ge 2 ] || die "$1 needs a value"; VAULT_OVERRIDE="$2"; shift 2 ;;
    -h|--help) usage 0 ;;
    -*) die "unknown option $1" ;;
    *) ENVIRONMENTS+=("$1"); shift ;;
  esac
done

if [ ${#ENVIRONMENTS[@]} -eq 0 ]; then
  for f in "$ROOT"/terraform/environments/*.tfvars; do
    ENVIRONMENTS+=("$(basename "$f" .tfvars)")
  done
fi
[ -z "$VAULT_OVERRIDE" ] || [ ${#ENVIRONMENTS[@]} -eq 1 ] || die "--vault needs exactly one environment"
for env in "${ENVIRONMENTS[@]}"; do
  [ -f "$ROOT/terraform/environments/$env.tfvars" ] || die "unknown environment '$env' (no terraform/environments/$env.tfvars)"
done
for f in "$KEYVAULT_TF" "$ROOT_TF" "$ROOT_VARS"; do [ -f "$f" ] || die "missing $f"; done
command -v jq >/dev/null || die "jq is not installed"

# --- Managed secret names --------------------------------------------------

# Prints "<secret name><TAB><guard variable or empty>" for every secret the
# keyvault module writes. A guard is the module variable in `count = var.X ? 1 : 0`.
parse_keyvault_module() {
  awk '
    function strip(s) { gsub(/^[ \t]+|[ \t]+$/, "", s); return s }
    /^resource "azurerm_key_vault_secret" "/ { kind = "secret"; guard = ""; lit = ""; fe = ""; depth = 0 }
    /^resource "random_password" "/ {
      kind = "random"; split($0, p, "\""); rname = p[4]; inset = 0; depth = 0
    }
    kind != "" {
      line = $0
      if (kind == "secret") {
        if (line ~ /^[ \t]*count[ \t]*=[ \t]*var\.[A-Za-z0-9_]+[ \t]*\?/) {
          match(line, /var\.[A-Za-z0-9_]+/); guard = substr(line, RSTART + 4, RLENGTH - 4)
        }
        if (line ~ /^[ \t]*name[ \t]*=[ \t]*"/) { split(line, p, "\""); lit = p[2] }
        if (line ~ /^[ \t]*for_each[ \t]*=.*random_password\./) {
          match(line, /random_password\.[A-Za-z0-9_]+/); fe = substr(line, RSTART + 16, RLENGTH - 16)
        }
      } else {
        if (line ~ /toset\(\[/) inset = 1
        if (inset) {
          tmp = line
          while (match(tmp, /"[^"]+"/)) { sets[rname] = sets[rname] " " substr(tmp, RSTART + 1, RLENGTH - 2); tmp = substr(tmp, RSTART + RLENGTH) }
          if (line ~ /\]\)/) inset = 0
        }
      }
      n = gsub(/\{/, "{", line); m = gsub(/\}/, "}", line); depth += n - m
      if (depth == 0 && (n + m) > 0) {
        if (kind == "secret") {
          if (lit != "") print lit "\t" guard
          else if (fe != "") pending[++np] = fe "\t" guard
          else { print "unparsed azurerm_key_vault_secret block" > "/dev/stderr"; exit 2 }
        }
        kind = ""
      }
    }
    END {
      for (i = 1; i <= np; i++) {
        split(pending[i], q, "\t")
        if (!(q[1] in sets)) { print "for_each source random_password." q[1] " not found" > "/dev/stderr"; exit 2 }
        k = split(strip(sets[q[1]]), names, " ")
        for (j = 1; j <= k; j++) print names[j] "\t" q[2]
      }
    }
  ' "$KEYVAULT_TF"
}

# Value of a root variable for an environment: tfvars, then the default in vars.tf.
root_variable() {
  local name="$1" env="$2" value
  value="$(awk -v n="$name" '$1 == n && $2 == "=" { sub(/^[^=]*=[ \t]*/, ""); sub(/[ \t]*#.*$/, ""); print; exit }' \
    "$ROOT/terraform/environments/$env.tfvars")"
  if [ -z "$value" ]; then
    value="$(awk -v n="$name" '
      $0 ~ "^variable \"" n "\"" { inside = 1; next }
      inside && /^}/ { exit }
      inside && $1 == "default" { sub(/^[^=]*=[ \t]*/, ""); print; exit }
    ' "$ROOT_VARS")"
  fi
  printf '%s' "$value"
}

# Resolves a keyvault module guard variable to true/false for an environment.
guard_enabled() {
  local guard="$1" env="$2" expr value
  expr="$(awk -v n="$guard" '$1 == n && $2 == "=" { sub(/^[^=]*=[ \t]*/, ""); print; exit }' "$ROOT_TF")"
  case "$expr" in
    true|false) value="$expr" ;;
    var.*) value="$(root_variable "${expr#var.}" "$env")" ;;
    *) value="" ;;
  esac
  case "$value" in
    true|false) printf '%s' "$value" ;;
    *) warn "cannot resolve '$guard' for $env (module input '$expr'); treating its secrets as unmanaged"; printf 'false' ;;
  esac
}

MODULE_SECRETS="$(parse_keyvault_module)" || die "could not parse $KEYVAULT_TF"
[ "$(grep -c . <<<"$MODULE_SECRETS")" -ge 10 ] || die "found too few managed secrets in $KEYVAULT_TF; the parser needs updating"

managed_names() {
  local env="$1" name guard
  while IFS=$'\t' read -r name guard; do
    if [ -z "$guard" ] || [ "$(guard_enabled "$guard" "$env")" = true ]; then
      printf '%s\n' "$name"
    fi
  done <<<"$MODULE_SECRETS" | sort -u
}

if [ "$LIST_MANAGED" = true ]; then
  for env in "${ENVIRONMENTS[@]}"; do
    managed_names "$env" | sed "s/^/$env\t/"
  done
  exit 0
fi

# --- Vault access ------------------------------------------------------------

vault_name() {
  local env="$1" url
  if [ -n "$VAULT_OVERRIDE" ]; then printf '%s' "$VAULT_OVERRIDE"; return; fi
  url="$(awk '$1 == "vaultUrl:" { print $2; exit }' \
    "$ROOT/clusters/$env/infrastructure/external-secrets-crs/clustersecretstore-patch.yaml" 2>/dev/null || true)"
  if [[ "$url" =~ ^https://([a-z0-9-]+)\.vault\.azure\.net/?$ ]]; then
    printf '%s' "${BASH_REMATCH[1]}"
  else
    local basename
    basename="$(root_variable basename "$env" | tr -d '"')"
    [ -n "$basename" ] || die "cannot find the vault for $env; pass --vault"
    printf 'velotime-%s' "$basename"
  fi
}

# Secret names any manifest in this repository reads (ExternalSecret remoteRef keys).
REPO_REFERENCES="$(grep -rhoE '^[[:space:]]*key:[[:space:]]*[A-Za-z0-9-]+[[:space:]]*$' \
  --include='*.yaml' --include='*.yml' "$ROOT/applications" "$ROOT/services" "$ROOT/infrastructure" "$ROOT/clusters" 2>/dev/null \
  | awk '{ print $2 }' | sort -u || true)"

if [ -n "$OUTPUT" ]; then
  [ ! -e "$OUTPUT" ] || die "$OUTPUT already exists; choose a new file"
  out_dir="$(cd "$(dirname "$OUTPUT")" 2>/dev/null && pwd -P)" || die "directory of $OUTPUT does not exist"
  case "$out_dir/" in
    "$(cd "$ROOT" && pwd -P)/"*) die "refusing to write secrets inside the repository ($out_dir); choose a path outside it" ;;
  esac
fi

command -v az >/dev/null || die "az is not installed"
az account show >/dev/null 2>&1 || die "az is not signed in; run 'az login' first"

if [ "$NAMES_ONLY" = false ]; then
  warn "the export contains PLAINTEXT secret values. Keep it out of git, store it encrypted, and delete it when done."
fi

results="$(mktemp)"
trap 'rm -f "$results"' EXIT
chmod 600 "$results"

for env in "${ENVIRONMENTS[@]}"; do
  vault="$(vault_name "$env")"
  managed="$(managed_names "$env")"
  log "$env: vault $vault, $(grep -c . <<<"$managed") Terraform-managed names"

  listing="$(az keyvault secret list --vault-name "$vault" -o json)" \
    || die "cannot list secrets in $vault (needs a Key Vault Secrets User/Officer role)"

  disabled="$(jq -r '.[] | select(.attributes.enabled == false) | .name' <<<"$listing")"
  [ -z "$disabled" ] || warn "$env: skipping disabled secrets: $(tr '\n' ' ' <<<"$disabled")"

  count=0
  while IFS= read -r name; do
    [ -n "$name" ] || continue
    grep -qxF "$name" <<<"$managed" && continue
    referenced=false
    grep -qxF "$name" <<<"$REPO_REFERENCES" && referenced=true
    if [ "$NAMES_ONLY" = true ]; then
      jq -n --arg e "$env" --arg v "$vault" --arg n "$name" --argjson r "$referenced" \
        '{environment: $e, vault: $v, name: $n, referencedInRepo: $r}' >>"$results"
    else
      # The value only travels through the pipe, never through arguments.
      az keyvault secret show --vault-name "$vault" --name "$name" -o json \
        | jq -c --arg e "$env" --arg v "$vault" --argjson r "$referenced" \
          '{environment: $e, vault: $v, name: .name, contentType: .contentType, tags: .tags, referencedInRepo: $r, value: .value}' \
          >>"$results" \
        || die "cannot read $name from $vault"
    fi
    count=$((count + 1))
  done < <(jq -r '.[] | select(.attributes.enabled != false) | .name' <<<"$listing" | sort)
  log "$env: $count unmanaged secrets"
done

if [ -n "$OUTPUT" ]; then
  (umask 077 && jq -s . "$results" >"$OUTPUT")
  log "wrote $OUTPUT (mode 600)"
else
  jq -s . "$results"
fi
