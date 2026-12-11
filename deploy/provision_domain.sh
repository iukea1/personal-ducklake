#!/usr/bin/env bash
# Provision a domain's storage on ci-runners, from this box (deploy/README.md). Idempotent: rerun any time.
#
#   deploy/provision_domain.sh NAME [--db-only] [--dry-run]
#
#   NAME            lower-case identifier, e.g. web, dagster
#   --db-only       Postgres role NAME + database NAME only (e.g. dagster's run/event storage)
#   (default)       role NAME + database NAME_lake (the DuckLake catalog) + SeaweedFS bucket NAME-lake (S3 names allow
#                   no '_') + S3 identity NAME in /opt/seaweedfs/s3.json limited to that bucket, then a config reload
#   --dry-run       read-only: discover the containers and what exists, print the planned commands (secrets masked)
#
# New credentials are never printed: they go to deploy/.secrets/NAME.env (mode 600, gitignored, blocked from being
# printed by .claude/hooks/guard_bash.py) for the operator to move into deploy/.env or .env, then delete. The
# password is written there BEFORE the role is created, so a failed run is retried with the same password.
# An existing role keeps its password (nothing is rotated); an existing identity keeps its keys.
#
# Backups: the Dagster `catalog_backup` job (platform location, 02:30 ET) dumps every database in
# stock_lake/orchestration/platform.py BACKUP_DBS; add a newly provisioned database there.
set -euo pipefail

usage() { sed -n '2,20p' "$0"; exit 2; }
NAME=""; DB_ONLY=0; DRY=0
for a in "$@"; do
    case "$a" in
        --db-only) DB_ONLY=1 ;;
        --dry-run) DRY=1 ;;
        -h|--help) usage ;;
        -*) echo "unknown option $a" >&2; usage ;;
        *) [ -z "$NAME" ] || usage; NAME="$a" ;;
    esac
done
[[ "$NAME" =~ ^[a-z][a-z0-9_]{1,30}$ ]] || { echo "NAME must match ^[a-z][a-z0-9_]{1,30}\$" >&2; usage; }
case "$NAME" in ducklake|postgres|lake|admin) echo "refusing reserved name $NAME" >&2; exit 2 ;; esac

SSH_HOST="${PROVISION_SSH_HOST:-ci-runners}"
PG_HOST_ADDR="${PROVISION_PG_HOST:-10.0.0.10}"       # how clients reach Postgres (written to the secrets file)
ROLE="$NAME"
if [ "$DB_ONLY" = 1 ]; then DB="$NAME"; else DB="${NAME}_lake"; fi
BUCKET="${NAME//_/-}-lake"
PREFIX="$(tr '[:lower:]' '[:upper:]' <<<"$NAME")_"
HERE="$(cd "$(dirname "$0")" && pwd)"
SECRETS_DIR="$HERE/.secrets"
SECRETS="$SECRETS_DIR/$NAME.env"

say() { printf '== %s\n' "$*"; }
remote() { ssh -o BatchMode=yes "$SSH_HOST" "$@"; }       # stdin passes through: secrets travel only on stdin
mutate() {  # mutate DESCRIPTION REMOTE_CMD [stdin from caller]: print; run unless --dry-run
    printf '+ [%s] ssh %s "%s"\n' "$1" "$SSH_HOST" "$2"
    if [ "$DRY" = 1 ]; then cat >/dev/null; return 0; fi
    remote "$2"
}

# --- discover (read-only, also in --dry-run) -------------------------------------------------------------------
say "discover containers on $SSH_HOST"
PG=$(remote "sudo -n docker ps --filter label=com.docker.compose.project=ducklake --filter label=com.docker.compose.service=postgres --format '{{.Names}}'")
[ -n "$PG" ] || { echo "no running ducklake postgres container on $SSH_HOST (compose /opt/ducklake)" >&2; exit 1; }
echo "   postgres: $PG"
SW=""
if [ "$DB_ONLY" = 0 ]; then
    SW=$(remote "sudo -n docker ps --filter label=com.docker.compose.project=seaweedfs --filter label=com.docker.compose.service=seaweedfs --format '{{.Names}}'")
    [ -n "$SW" ] || { echo "no running seaweedfs container on $SSH_HOST (compose /opt/seaweedfs)" >&2; exit 1; }
    echo "   seaweedfs: $SW"
fi

# psql as the container's superuser ($POSTGRES_USER inside the container: its value never leaves the box).
PSQL="sudo -n docker exec -i $PG sh -c 'psql -X -q -At -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d postgres'"
pg_query() { printf '%s\n' "$1" | remote "$PSQL"; }

ROLE_EXISTS=$(pg_query "SELECT count(*) FROM pg_roles WHERE rolname = '$ROLE';")
DB_EXISTS=$(pg_query "SELECT count(*) FROM pg_database WHERE datname = '$DB';")
echo "   role $ROLE exists: $ROLE_EXISTS   database $DB exists: $DB_EXISTS"

# --- secrets -----------------------------------------------------------------------------------------------------
gen() { python3 -c "import secrets, string, sys; a = string.ascii_letters + string.digits; print(''.join(secrets.choice(a) for _ in range(int(sys.argv[1]))))" "$1"; }
secret_get() { [ -f "$SECRETS" ] && sed -n "s/^$1=//p" "$SECRETS" | head -n1 || true; }
secret_put() {  # append NAME=value to the secrets file (mode 600); never echoed
    if [ "$DRY" = 1 ]; then printf '+ write %s=<secret> to %s (mode 600)\n' "$1" "$SECRETS"; return; fi
    (umask 077; mkdir -p "$SECRETS_DIR"; touch "$SECRETS"); chmod 600 "$SECRETS"
    printf '%s=%s\n' "$1" "$2" >> "$SECRETS"
}

if [ "$DB_ONLY" = 1 ] && [ "$NAME" = dagster ]; then
    K_HOST=DAGSTER_POSTGRES_HOST K_PORT=DAGSTER_POSTGRES_PORT K_USER=DAGSTER_POSTGRES_USER
    K_PW=DAGSTER_POSTGRES_PASSWORD K_DB=DAGSTER_POSTGRES_DB
else
    K_HOST="${PREFIX}PGHOST" K_PORT="${PREFIX}PGPORT" K_USER="${PREFIX}PGUSER" K_PW="${PREFIX}PGPASSWORD" K_DB="${PREFIX}PGDATABASE"
fi

PW=""
if [ "$ROLE_EXISTS" = 0 ]; then
    PW="$(secret_get "$K_PW")"
    if [ -z "$PW" ]; then
        PW="$(gen 40)"
        say "new password for role $ROLE -> $SECRETS"
        secret_put "$K_HOST" "$PG_HOST_ADDR"
        secret_put "$K_PORT" 5432
        secret_put "$K_USER" "$ROLE"
        secret_put "$K_DB" "$DB"
        if [ "$DB_ONLY" = 0 ]; then
            # lakekit.Domain settings for a prefixed domain (lakekit/domain.py); S3_ENDPOINT falls back to the
            # unprefixed one (same store).
            secret_put "${PREFIX}DUCKLAKE_PG" "host=$PG_HOST_ADDR port=5432 dbname=$DB user=$ROLE"
            secret_put "${PREFIX}DUCKLAKE_DATA_PATH" "s3://$BUCKET/"
        fi
        secret_put "$K_PW" "$PW"
    else
        say "reusing the password already in $SECRETS (an earlier run stopped before creating the role)"
    fi
else
    say "role $ROLE exists: password unchanged (rotate by hand with ALTER ROLE if needed)"
fi

# --- Postgres: role + database -------------------------------------------------------------------------------------
# Everything, password included, goes over stdin; identifiers and literals are quoted by format(%I / %L).
say "postgres: role $ROLE, database $DB (owner $ROLE, UTC, no PUBLIC connect)"
{
    printf '\\set role %s\n\\set db %s\n' "$ROLE" "$DB"
    if [ "$ROLE_EXISTS" = 0 ]; then
        if [ "$DRY" = 1 ]; then printf '\\set pw <masked>\n'; else printf "\\\\set pw '%s'\n" "$PW"; fi
        printf '%s\n' "SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'role', :'pw') \\gexec"
    fi
    cat <<'SQL'
SELECT format('CREATE DATABASE %I OWNER %I', :'db', :'role')
 WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = :'db') \gexec
SELECT format('ALTER DATABASE %I SET timezone TO %L', :'db', 'UTC') \gexec
SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC', :'db') \gexec
SELECT format('GRANT ALL ON DATABASE %I TO %I', :'db', :'role') \gexec
SQL
} | if [ "$DRY" = 1 ]; then
    printf '+ [psql] ssh %s %s <<SQL\n' "$SSH_HOST" "$PSQL"; sed 's/^/    /'; echo '  SQL'
else
    remote "$PSQL"
fi

# --- SeaweedFS: bucket + identity ------------------------------------------------------------------------------------
if [ "$DB_ONLY" = 0 ]; then
    WEED="sudo -n docker exec -i $SW weed shell -master=localhost:9333"
    HAS_BUCKET=$(echo "s3.bucket.list" | remote "$WEED" 2>/dev/null | awk '{print $1}' | grep -cx "$BUCKET" || true)
    HAS_ID=$(remote "sudo -n python3 -c 'import json,sys; d=json.load(open(\"/opt/seaweedfs/s3.json\")); print(sum(i.get(\"name\")==sys.argv[1] for i in d.get(\"identities\",[])))' $NAME")
    echo "   bucket $BUCKET exists: $HAS_BUCKET   identity $NAME exists: $HAS_ID"

    if [ "$HAS_BUCKET" = 0 ]; then
        echo "s3.bucket.create -name $BUCKET" | mutate "create bucket" "$WEED"
    fi

    if [ "$HAS_ID" = 0 ]; then
        AK="$(secret_get "${PREFIX}S3_ACCESS_KEY_ID")"; SK="$(secret_get "${PREFIX}S3_SECRET_ACCESS_KEY")"
        if [ -z "$AK" ] || [ -z "$SK" ]; then
            AK="$(gen 20 | tr '[:lower:]' '[:upper:]')"; SK="$(gen 40)"
            secret_put "${PREFIX}S3_ACCESS_KEY_ID" "$AK"
            secret_put "${PREFIX}S3_SECRET_ACCESS_KEY" "$SK"
        fi
        [ "$DRY" = 1 ] && { AK='<masked>'; SK='<masked>'; }
        # Remote python reads the keys from stdin (never argv). s3.json is bind-mounted as a single file into the
        # container, so it is rewritten IN PLACE (r+, truncate): a rename would leave the container on the old inode.
        say "s3.json: add identity $NAME limited to bucket $BUCKET (backup s3.json.bak-<ts> first), then reload"
        printf '%s\n%s\n' "$AK" "$SK" | mutate "add identity" "sudo -n python3 -c '
import json, shutil, sys, time
name, bucket = sys.argv[1], sys.argv[2]
ak, sk = sys.stdin.read().split()
p = \"/opt/seaweedfs/s3.json\"
d = json.load(open(p))
if any(i.get(\"name\") == name for i in d.get(\"identities\", [])):
    sys.exit(0)
shutil.copy2(p, p + \".bak-\" + time.strftime(\"%Y%m%dT%H%M%S\"))
d.setdefault(\"identities\", []).append({\"name\": name, \"credentials\": [{\"accessKey\": ak, \"secretKey\": sk}],
    \"actions\": [a + \":\" + bucket for a in (\"Read\", \"Write\", \"List\", \"Tagging\")]})
with open(p, \"r+\") as f:
    f.write(json.dumps(d, indent=2) + \"\\n\"); f.truncate()
' $NAME $BUCKET"
        # Reload: `weed` is PID 1 of the container, and its 4.50 binary has grace.OnReload + loadS3ApiConfigurationFromFile
        # (checked 2026-12-02), i.e. a SIGHUP hook that rereads -s3.config. Not exercised yet: check the container is
        # still Up and the new key works. If the key is refused, run
        # `sudo docker compose -f /opt/seaweedfs/docker-compose.yml restart seaweedfs` in a quiet window (S3 is down
        # for a few seconds; running writers retry).
        mutate "reload s3 config" "sudo -n docker kill -s HUP $SW" </dev/null
        echo "   verify: aws --endpoint-url http://10.0.0.10:8333 s3 ls s3://$BUCKET with the new key (from $SECRETS)"
    fi
fi

# --- backups -------------------------------------------------------------------------------------------------------
JOBS=$(remote "sudo -n sh -c 'crontab -l 2>/dev/null; cat /etc/cron.d/* 2>/dev/null; systemctl list-timers --all --no-legend 2>/dev/null' | grep -ciE 'pg_dump|ducklake-backup' || true")
if [ "${JOBS:-0}" = 0 ]; then
    say "backups: add $DB to BACKUP_DBS in stock_lake/orchestration/platform.py (Dagster catalog_backup) if it isn't there"
else
    say "backups: a dump job exists on $SSH_HOST: add database $DB to it by hand"
fi

[ "$DRY" = 1 ] && say "dry run: nothing changed" || say "done; move the lines of $SECRETS into deploy/.env (or .env), then delete it"
