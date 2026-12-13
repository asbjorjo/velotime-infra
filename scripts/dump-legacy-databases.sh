#!/usr/bin/env bash
# Dump the legacy VeloTimer v1 databases for archiving before they are retired.
#
# Two databases, the ones Users.Migration read:
#   velotimer  the v1 PostgreSQL database (connection "velotimerdb", schema
#              velotimer, passings in velotimer.passing). Dumped with pg_dump
#              in custom format (-Fc): compressed, one consistent snapshot,
#              restorable table by table with pg_restore.
#   identity   the v1 ASP.NET Identity database on Azure SQL Database
#              (connection "velotimeridentitydb", "Azure" in v1). Azure SQL
#              has no BACKUP TO DISK, so it is exported with SqlPackage to a
#              .bacpac (schema plus data, importable into SQL Server or Azure
#              SQL). An export is NOT transactionally consistent: run it while
#              nothing writes to the database (v1 stopped), or export a copy
#              made with 'az sql db copy'.
#
# Usage:
#   scripts/dump-legacy-databases.sh -o DIR [options] [velotimer|identity...]
#
# Targets default to both.
#
# Connection strings come from the environment, in the ADO.NET form the apps
# used (Npgsql "Host=...;Database=...;Username=...;Password=..." and SqlClient
# "Server=tcp:...;Initial Catalog=...;User ID=...;Password=..."):
#   VELOTIMERDB          the v1 PostgreSQL database
#   VELOTIMERIDENTITYDB  the v1 Identity database
# or, with --from-keyvault, from the Key Vault secrets velotimerdb and
# velotimeridentitydb that the velotime-users-migration ExternalSecret reads.
# Read them without echoing, for example:
#   read -rs VELOTIMERDB && export VELOTIMERDB
#
# Options:
#   -o, --output DIR         Write the dumps here. Created mode 700; must be
#                            outside this repository. Existing dump files are
#                            never overwritten.
#   --from-keyvault ENV      Read connection strings from ENV's vault
#                            (development or production; needs az login)
#   --vault NAME             Vault name override (with --from-keyvault)
#   --docker                 Run pg_dump and sqlpackage in containers even
#                            when they are installed locally
#   --pg-image IMAGE         pg_dump image (default postgres:18)
#   --pg-port PORT           PostgreSQL port override. Default: the
#                            connection string's, except Azure's built-in
#                            PgBouncer port 6432, which becomes 5432 (pg_dump
#                            needs a session, not a transaction-mode pool)
#   --sqlpackage-image IMAGE SDK image that installs the sqlpackage dotnet
#                            tool (default mcr.microsoft.com/dotnet/sdk:10.0)
#   -n, --dry-run            Parse the connection strings and print what would
#                            run (no passwords), without connecting
#   -h, --help               Show this help
#
# Output, per run, in DIR:
#   velotimer-<UTC timestamp>.dump        pg_dump custom format
#   velotimer-<UTC timestamp>.toc         pg_restore --list of the dump
#   identity-<UTC timestamp>.bacpac       SqlPackage export
#   SHA256SUMS                            appended with each file
#
# THE DUMPS HOLD PERSONAL DATA (riders, emails, password hashes). Keep them
# encrypted and out of git.
#
# Tools: pg_dump/pg_restore (same or newer major than the server) and
# sqlpackage ('dotnet tool install -g microsoft.sqlpackage'). When a tool is
# missing, or the local pg_dump is older than the server, the script runs it
# in a container instead. Containers stream through stdout, so this also
# works with the devcontainer's host Docker socket (no bind mounts).
# The Azure SQL server firewall must allow your public IP.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

OUTPUT=""
KEYVAULT_ENV=""
VAULT_OVERRIDE=""
FORCE_DOCKER=false
DRY_RUN=false
PG_IMAGE="postgres:18"
PG_PORT_OVERRIDE=""
SQLPACKAGE_IMAGE="mcr.microsoft.com/dotnet/sdk:10.0"
TARGETS=()

usage() { sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }
log() { printf '==> %s\n' "$*" >&2; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    -o|--output) OUTPUT="${2:?}"; shift 2 ;;
    --from-keyvault) KEYVAULT_ENV="${2:?}"; shift 2 ;;
    --vault) VAULT_OVERRIDE="${2:?}"; shift 2 ;;
    --docker) FORCE_DOCKER=true; shift ;;
    --pg-image) PG_IMAGE="${2:?}"; shift 2 ;;
    --pg-port) PG_PORT_OVERRIDE="${2:?}"; shift 2 ;;
    --sqlpackage-image) SQLPACKAGE_IMAGE="${2:?}"; shift 2 ;;
    -n|--dry-run) DRY_RUN=true; shift ;;
    -h|--help) usage 0 ;;
    velotimer|identity) TARGETS+=("$1"); shift ;;
    *) printf 'unknown argument: %s\n\n' "$1" >&2; usage 2 ;;
  esac
done
[ ${#TARGETS[@]} -gt 0 ] || TARGETS=(velotimer identity)
[ -n "$OUTPUT" ] || [ "$DRY_RUN" = true ] || die "pass -o DIR (outside this repository)"
[ -z "$VAULT_OVERRIDE" ] || [ -n "$KEYVAULT_ENV" ] || die "--vault needs --from-keyvault"

wants() { local t; for t in "${TARGETS[@]}"; do [ "$t" = "$1" ] && return 0; done; return 1; }

# --- Connection strings -------------------------------------------------------

vault_name() {
  local env="$1" url
  if [ -n "$VAULT_OVERRIDE" ]; then printf '%s' "$VAULT_OVERRIDE"; return; fi
  url="$(awk '$1 == "vaultUrl:" { print $2; exit }' \
    "$ROOT/clusters/$env/infrastructure/external-secrets-crs/clustersecretstore-patch.yaml" 2>/dev/null || true)"
  [[ "$url" =~ ^https://([a-z0-9-]+)\.vault\.azure\.net/?$ ]] || die "cannot find the vault for $env; pass --vault"
  printf '%s' "${BASH_REMATCH[1]}"
}

if [ -n "$KEYVAULT_ENV" ]; then
  command -v az >/dev/null || die "az is not installed"
  vault="$(vault_name "$KEYVAULT_ENV")"
  log "reading connection strings from vault $vault"
  # Values go into variables only, never into arguments.
  if wants velotimer; then
    VELOTIMERDB="$(az keyvault secret show --vault-name "$vault" --name velotimerdb --query value -o tsv)" \
      || die "cannot read velotimerdb from $vault"
  fi
  if wants identity; then
    VELOTIMERIDENTITYDB="$(az keyvault secret show --vault-name "$vault" --name velotimeridentitydb --query value -o tsv)" \
      || die "cannot read velotimeridentitydb from $vault"
  fi
fi

# Split an ADO.NET connection string into lowercased "key<TAB>value" lines.
# Handles key=value;key="quoted;value";key='x' and doubled quotes inside quotes.
ado_pairs() {
  local s="$1" i=0 n=${#1} c key="" val="" inval=false quote="" quoted=false
  while [ $i -le "$n" ]; do
    c="${s:i:1}"
    if [ $i -eq "$n" ] || { [ -z "$quote" ] && [ "$c" = ";" ]; }; then
      key="$(printf '%s' "$key" | tr '[:upper:]' '[:lower:]' | sed 's/^[[:space:]]*//; s/[[:space:]]*$//; s/[[:space:]][[:space:]]*/ /g')"
      [ "$quoted" = true ] || val="$(sed 's/[[:space:]]*$//' <<<"$val")"
      [ -z "$key" ] || printf '%s\t%s\n' "$key" "$val"
      key=""; val=""; inval=false; quoted=false
    elif [ "$inval" = false ]; then
      if [ "$c" = "=" ]; then
        inval=true
      else
        key+="$c"
      fi
    elif [ -n "$quote" ]; then
      if [ "$c" = "$quote" ]; then
        if [ "${s:i+1:1}" = "$quote" ]; then val+="$c"; i=$((i + 1)); else quote=""; fi
      else
        val+="$c"
      fi
    elif [ -z "$val" ] && { [ "$c" = '"' ] || [ "$c" = "'" ]; }; then
      quote="$c"; quoted=true
    elif [ -n "$val" ] || [[ "$c" != [[:space:]] ]]; then
      val+="$c"
    fi
    i=$((i + 1))
  done
}

ado_get() { # ado_get "$pairs" key [alias...]
  local pairs="$1" k; shift
  for k in "$@"; do
    awk -F '\t' -v k="$k" '$1 == k { v = $2; f = 1 } END { if (f) print v; else exit 1 }' <<<"$pairs" && return 0
  done
  return 1
}

# Npgsql -> libpq environment variables (PG*). The password never reaches argv.
postgres_env() {
  local pairs sslmode root
  [[ "$1" != postgres://* && "$1" != postgresql://* ]] \
    || die "VELOTIMERDB is a URI; use the Npgsql form Host=...;Database=...;Username=...;Password=..."
  pairs="$(ado_pairs "$1")"
  PGHOST="$(ado_get "$pairs" host server)" || die "VELOTIMERDB has no Host"
  PGPORT="$(ado_get "$pairs" port || echo 5432)"
  PGDATABASE="$(ado_get "$pairs" database db)" || die "VELOTIMERDB has no Database"
  PGUSER="$(ado_get "$pairs" username "user id" "user name" userid user uid)" || die "VELOTIMERDB has no Username"
  PGPASSWORD="$(ado_get "$pairs" password pwd || true)"
  sslmode="$(ado_get "$pairs" "ssl mode" sslmode || echo prefer)"
  case "$(tr '[:upper:]' '[:lower:]' <<<"$sslmode" | tr -d ' _-')" in
    disable) PGSSLMODE=disable ;;
    allow) PGSSLMODE=allow ;;
    prefer) PGSSLMODE=prefer ;;
    require) PGSSLMODE=require ;;
    verifyca) PGSSLMODE=verify-ca ;;
    verifyfull) PGSSLMODE=verify-full ;;
    *) die "VELOTIMERDB has an unknown SSL Mode '$sslmode'" ;;
  esac
  if root="$(ado_get "$pairs" "root certificate" rootcertificate)"; then
    export PGSSLROOTCERT="$root"
  elif [[ "$PGSSLMODE" == verify-* ]]; then
    # Npgsql verifies against the system trust store; libpq would look for
    # ~/.postgresql/root.crt. "system" (libpq 16+) matches Npgsql.
    export PGSSLROOTCERT=system
  fi
  if [ -n "$PG_PORT_OVERRIDE" ]; then
    PGPORT="$PG_PORT_OVERRIDE"
  elif [ "$PGPORT" = 6432 ] && [[ "$PGHOST" == *.postgres.database.azure.com ]]; then
    log "velotimer: $PGHOST:6432 is Azure's PgBouncer; connecting to 5432 instead (override with --pg-port)"
    PGPORT=5432
  fi
  export PGHOST PGPORT PGDATABASE PGUSER PGPASSWORD PGSSLMODE
  export PGAPPNAME="velotime-legacy-dump" PGCONNECT_TIMEOUT=15
}

identity_describe() {
  local pairs server db
  pairs="$(ado_pairs "$1")"
  server="$(ado_get "$pairs" server "data source" address addr "network address")" || die "VELOTIMERIDENTITYDB has no Server"
  db="$(ado_get "$pairs" "initial catalog" database)" || die "VELOTIMERIDENTITYDB has no Initial Catalog"
  printf '%s/%s' "$server" "$db"
  [[ "$server" == *.database.windows.net* ]] || warn "identity server $server is not Azure SQL Database; a .bacpac still works, or use BACKUP DATABASE on a VM"
}

if wants velotimer; then
  [ -n "${VELOTIMERDB:-}" ] || die "set VELOTIMERDB or pass --from-keyvault"
  postgres_env "$VELOTIMERDB"
fi
if wants identity; then
  [ -n "${VELOTIMERIDENTITYDB:-}" ] || die "set VELOTIMERIDENTITYDB or pass --from-keyvault"
  IDENTITY_TARGET="$(identity_describe "$VELOTIMERIDENTITYDB")"
  export VELOTIMERIDENTITYDB
fi

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"

if [ "$DRY_RUN" = true ]; then
  if wants velotimer; then
    printf 'velotimer\thost=%s port=%s dbname=%s user=%s sslmode=%s sslrootcert=%s (%s)\n' \
      "$PGHOST" "$PGPORT" "$PGDATABASE" "$PGUSER" "$PGSSLMODE" "${PGSSLROOTCERT:-default}" "$([ -n "$PGPASSWORD" ] && echo "with password" || echo "no password")"
    printf 'velotimer\tpg_dump --format=custom --compress=6 > %s\n' "${OUTPUT:-DIR}/velotimer-$STAMP.dump"
  fi
  if wants identity; then
    printf 'identity\t%s\n' "$IDENTITY_TARGET"
    printf 'identity\tsqlpackage /Action:Export > %s\n' "${OUTPUT:-DIR}/identity-$STAMP.bacpac"
  fi
  exit 0
fi

# --- Output directory -----------------------------------------------------------

parent="$(cd "$(dirname "$OUTPUT")" 2>/dev/null && pwd -P)" || die "the parent directory of $OUTPUT does not exist"
case "$parent/$(basename "$OUTPUT")/" in
  "$(cd "$ROOT" && pwd -P)/"*) die "refusing to write dumps inside the repository ($parent/$(basename "$OUTPUT")); choose a path outside it" ;;
esac
mkdir -p "$OUTPUT"
chmod 700 "$OUTPUT"
OUTPUT="$(cd "$OUTPUT" && pwd -P)"
umask 077
warn "the dumps contain personal data. Keep them encrypted and out of git."

have() { command -v "$1" >/dev/null 2>&1; }
need_docker() { have docker || die "$1 is not installed and docker is not available"; }

checksum() { (cd "$OUTPUT" && sha256sum "$(basename "$1")" >>SHA256SUMS); }

# --- PostgreSQL -------------------------------------------------------------------

pg_major() { sed -E 's/.* ([0-9]+)(\.[0-9]+)*.*/\1/' <<<"$1"; }

dump_velotimer() {
  local file="$OUTPUT/velotimer-$STAMP.dump" toc="$OUTPUT/velotimer-$STAMP.toc"
  local use_docker="$FORCE_DOCKER" server local_major
  local pgenv=(-e PGHOST -e PGPORT -e PGDATABASE -e PGUSER -e PGPASSWORD -e PGSSLMODE -e PGAPPNAME -e PGCONNECT_TIMEOUT)
  [ -z "${PGSSLROOTCERT:-}" ] || pgenv+=(-e PGSSLROOTCERT)

  if [ "$use_docker" = false ]; then
    if ! have pg_dump || ! have pg_restore; then
      use_docker=true
    elif [ "${PGSSLROOTCERT:-}" = system ] && [ "$(pg_major "$(pg_dump --version)")" -lt 16 ]; then
      warn "local pg_dump is older than 16 and cannot use sslrootcert=system; using $PG_IMAGE"
      use_docker=true
    elif have psql; then
      server="$(psql -XAtqc 'show server_version_num')" || die "cannot connect to $PGHOST/$PGDATABASE"
      local_major="$(pg_major "$(pg_dump --version)")"
      if [ "$local_major" -lt "$((server / 10000))" ]; then
        warn "local pg_dump $local_major is older than the server ($((server / 10000))); using $PG_IMAGE"
        use_docker=true
      fi
    fi
  fi
  [ "$use_docker" = false ] || need_docker pg_dump
  [ -z "${PGSSLROOTCERT:-}" ] || [ "$PGSSLROOTCERT" = system ] || [ "$use_docker" = false ] \
    || die "Root Certificate is set, which does not work with containers; install pg_dump locally"

  log "velotimer: dumping $PGHOST/$PGDATABASE to $file (15M+ passings, expect several minutes)"
  if [ "$use_docker" = true ]; then
    docker run --rm "${pgenv[@]}" "$PG_IMAGE" \
      pg_dump --format=custom --compress=6 --verbose >"$file"
    docker run --rm -i "$PG_IMAGE" pg_restore --list <"$file" >"$toc"
  else
    pg_dump --format=custom --compress=6 --verbose --file="$file"
    pg_restore --list "$file" >"$toc"
  fi
  [ -s "$file" ] || die "velotimer: the dump is empty"
  grep -q 'TABLE DATA velotimer passing' "$toc" || warn "velotimer: no TABLE DATA for velotimer.passing in the dump; check $toc"
  checksum "$file"; checksum "$toc"
  log "velotimer: $(du -h "$file" | cut -f1), $(grep -c 'TABLE DATA' "$toc") tables with data"
}

# --- Azure SQL (Identity) --------------------------------------------------------

dump_identity() {
  local file="$OUTPUT/identity-$STAMP.bacpac"
  log "identity: exporting $IDENTITY_TARGET to $file"
  # SqlPackage takes the connection string as an argument; it is expanded
  # inside the child shell from the environment so it stays out of this
  # script's command lines, but is visible to local 'ps' while sqlpackage runs.
  if [ "$FORCE_DOCKER" = false ] && have sqlpackage; then
    sh -c 'exec sqlpackage /Action:Export /SourceConnectionString:"$VELOTIMERIDENTITYDB" /TargetFile:"$1"' sh "$file"
  else
    need_docker sqlpackage
    log "identity: running sqlpackage in $SQLPACKAGE_IMAGE"
    docker run --rm -e VELOTIMERIDENTITYDB -e DOTNET_CLI_TELEMETRY_OPTOUT=1 -e DOTNET_NOLOGO=1 "$SQLPACKAGE_IMAGE" sh -c '
      set -e
      dotnet tool install --tool-path /tmp/tools microsoft.sqlpackage >&2
      /tmp/tools/sqlpackage /Action:Export /SourceConnectionString:"$VELOTIMERIDENTITYDB" /TargetFile:/tmp/identity.bacpac >&2
      cat /tmp/identity.bacpac' >"$file"
  fi
  [ -s "$file" ] || die "identity: the export is empty"
  if have unzip; then
    unzip -l "$file" | grep -q 'model.xml' || die "identity: $file is not a valid .bacpac (no model.xml)"
  fi
  checksum "$file"
  log "identity: $(du -h "$file" | cut -f1)"
}

wants velotimer && dump_velotimer
wants identity && dump_identity

log "done. Files and checksums in $OUTPUT"
