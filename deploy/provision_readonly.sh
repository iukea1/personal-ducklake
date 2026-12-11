#!/usr/bin/env bash
# Provision READ-ONLY lake credentials on ci-runners, from this box (deploy/README.md "Workspace"). Idempotent.
#
#   deploy/provision_readonly.sh [NAME] [--dry-run]      # NAME default lake_ro
#
#   Postgres  login role NAME (NOSUPERUSER NOCREATEDB NOCREATEROLE, default_transaction_read_only on) with CONNECT on
#             each catalog database, USAGE on its schemas, SELECT on every table, and default privileges so tables
#             the owners create later are readable too. No INSERT/UPDATE/DELETE/TRUNCATE anywhere.
#   SeaweedFS S3 identity NAME in /opt/seaweedfs/s3.json with only Read + List on each bucket (in-place edit + HUP,
#             the provision_domain.sh pattern); an existing identity has its actions reset to exactly that.
#   --dry-run read-only: discover the containers and what exists, print the planned commands (secrets masked)
#
#   PROVISION_RO_DBS      catalog databases (default "ducklake web_lake": markets, web)
#   PROVISION_RO_BUCKETS  buckets (default "lake web-lake")
#
# Credentials are never printed: they go to deploy/.secrets/NAME.env (mode 600, gitignored) as LAKE_RO_PGUSER,
# LAKE_RO_PGPASSWORD, LAKE_RO_S3_ACCESS_KEY_ID, LAKE_RO_S3_SECRET_ACCESS_KEY (the names deploy/notebooks_env.py
# reads), written BEFORE the role/identity exist so a failed run retries with the same secrets. An existing role keeps
# its password and an existing identity its keys.
set -euo pipefail

usage() { sed -n '2,21p' "$0"; exit 2; }
NAME=""; DRY=0
for a in "$@"; do
    case "$a" in
        --dry-run) DRY=1 ;;
        -h|--help) usage ;;
        -*) echo "unknown option $a" >&2; usage ;;
        *) [ -z "$NAME" ] || usage; NAME="$a" ;;
    esac
done
NAME="${NAME:-lake_ro}"
[[ "$NAME" =~ ^[a-z][a-z0-9_]{1,30}$ ]] || { echo "NAME must match ^[a-z][a-z0-9_]{1,30}\$" >&2; usage; }
case "$NAME" in ducklake|postgres|lake|admin|web) echo "refusing reserved name $NAME" >&2; exit 2 ;; esac

SSH_HOST="${PROVISION_SSH_HOST:-ci-runners}"
read -ra DBS <<<"${PROVISION_RO_DBS:-ducklake web_lake}"
read -ra BUCKETS <<<"${PROVISION_RO_BUCKETS:-lake web-lake}"
for d in "${DBS[@]}"; do [[ "$d" =~ ^[a-z][a-z0-9_]*$ ]] || { echo "bad database name $d" >&2; exit 2; }; done
for b in "${BUCKETS[@]}"; do [[ "$b" =~ ^[a-z0-9][a-z0-9.-]*$ ]] || { echo "bad bucket name $b" >&2; exit 2; }; done
HERE="$(cd "$(dirname "$0")" && pwd)"
SECRETS_DIR="$HERE/.secrets"
SECRETS="$SECRETS_DIR/$NAME.env"
K_USER=LAKE_RO_PGUSER K_PW=LAKE_RO_PGPASSWORD K_AK=LAKE_RO_S3_ACCESS_KEY_ID K_SK=LAKE_RO_S3_SECRET_ACCESS_KEY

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
SW=$(remote "sudo -n docker ps --filter label=com.docker.compose.project=seaweedfs --filter label=com.docker.compose.service=seaweedfs --format '{{.Names}}'")
[ -n "$SW" ] || { echo "no running seaweedfs container on $SSH_HOST (compose /opt/seaweedfs)" >&2; exit 1; }
echo "   postgres: $PG   seaweedfs: $SW"

# psql as the container's superuser ($POSTGRES_USER inside the container: its value never leaves the box).
psql_cmd() { echo "sudo -n docker exec -i $PG sh -c 'psql -X -q -At -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d $1'"; }
pg_query() { printf '%s\n' "$1" | remote "$(psql_cmd postgres)"; }

echo "   server: $(pg_query 'SHOW server_version;')"
ROLE_EXISTS=$(pg_query "SELECT count(*) FROM pg_roles WHERE rolname = '$NAME';")
echo "   role $NAME exists: $ROLE_EXISTS"
for d in "${DBS[@]}"; do
    n=$(pg_query "SELECT count(*) FROM pg_database WHERE datname = '$d';")
    [ "$n" = 1 ] || { echo "database $d does not exist on $PG" >&2; exit 1; }
    echo "   database $d: owner $(pg_query "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = '$d';"), schemas $(printf '%s\n' "SELECT string_agg(nspname, ',' ORDER BY nspname) FROM pg_namespace WHERE nspname NOT LIKE 'pg\\_%' AND nspname <> 'information_schema';" | remote "$(psql_cmd "$d")")"
done

# --- secrets -----------------------------------------------------------------------------------------------------
gen() { python3 -c "import secrets, string, sys; a = string.ascii_letters + string.digits; print(''.join(secrets.choice(a) for _ in range(int(sys.argv[1]))))" "$1"; }
secret_get() { [ -f "$SECRETS" ] && sed -n "s/^$1=//p" "$SECRETS" | head -n1 || true; }
secret_put() {  # append NAME=value to the secrets file (mode 600); never echoed
    if [ "$DRY" = 1 ]; then printf '+ write %s=<secret> to %s (mode 600)\n' "$1" "$SECRETS"; return; fi
    (umask 077; mkdir -p "$SECRETS_DIR"; touch "$SECRETS"); chmod 600 "$SECRETS"
    printf '%s=%s\n' "$1" "$2" >> "$SECRETS"
}

PW=""
if [ "$ROLE_EXISTS" = 0 ]; then
    PW="$(secret_get "$K_PW")"
    if [ -z "$PW" ]; then
        PW="$(gen 40)"
        say "new password for role $NAME -> $SECRETS"
        [ -n "$(secret_get "$K_USER")" ] || secret_put "$K_USER" "$NAME"
        secret_put "$K_PW" "$PW"
    else
        say "reusing the password already in $SECRETS (an earlier run stopped before creating the role)"
    fi
else
    say "role $NAME exists: password unchanged (rotate by hand with ALTER ROLE if needed)"
fi

# --- Postgres: role, then grants per catalog database ----------------------------------------------------------
say "postgres: role $NAME (login, no create, read-only transactions by default)"
{
    printf '\\set role %s\n' "$NAME"
    if [ "$ROLE_EXISTS" = 0 ]; then
        if [ "$DRY" = 1 ]; then printf '\\set pw <masked>\n'; else printf "\\\\set pw '%s'\n" "$PW"; fi
        printf '%s\n' "SELECT format('CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION', :'role', :'pw') \\gexec"
    fi
    cat <<'SQL'
SELECT format('ALTER ROLE %I NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', :'role') \gexec
SELECT format('ALTER ROLE %I SET default_transaction_read_only = on', :'role') \gexec
SQL
    for d in "${DBS[@]}"; do
        printf '%s\n' "SELECT format('GRANT CONNECT ON DATABASE %I TO %I', '$d', :'role') \\gexec"
    done
} | if [ "$DRY" = 1 ]; then
    printf '+ [psql] ssh %s %s <<SQL\n' "$SSH_HOST" "$(psql_cmd postgres)"; sed 's/^/    /'; echo '  SQL'
else
    remote "$(psql_cmd postgres)"
fi

for d in "${DBS[@]}"; do
    say "postgres: $d: USAGE on its schemas, SELECT on every table, default SELECT on future tables"
    {
        printf '\\set role %s\n' "$NAME"
        cat <<'SQL'
SELECT format('GRANT USAGE ON SCHEMA %I TO %I', nspname, :'role')
  FROM pg_namespace WHERE nspname NOT LIKE 'pg\_%' AND nspname <> 'information_schema' \gexec
SELECT format('GRANT SELECT ON ALL TABLES IN SCHEMA %I TO %I', nspname, :'role')
  FROM pg_namespace WHERE nspname NOT LIKE 'pg\_%' AND nspname <> 'information_schema' \gexec
SELECT DISTINCT format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA %I GRANT SELECT ON TABLES TO %I',
                       o.owner, n.nspname, :'role')
  FROM pg_namespace n
  CROSS JOIN (SELECT pg_get_userbyid(datdba) AS owner FROM pg_database WHERE datname = current_database()
              UNION SELECT tableowner FROM pg_tables WHERE schemaname NOT LIKE 'pg\_%'
                                                     AND schemaname <> 'information_schema') o
 WHERE n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema' AND o.owner <> :'role' \gexec
SELECT format('%s: %s tables readable by %s', current_database(), count(*), :'role')
  FROM pg_tables WHERE has_table_privilege(:'role', format('%I.%I', schemaname, tablename), 'SELECT')
                   AND schemaname NOT LIKE 'pg\_%' AND schemaname <> 'information_schema';
SELECT format('%s: %s tables WRITABLE by %s (must be 0)', current_database(), count(*), :'role')
  FROM pg_tables WHERE (has_table_privilege(:'role', format('%I.%I', schemaname, tablename), 'INSERT')
                     OR has_table_privilege(:'role', format('%I.%I', schemaname, tablename), 'UPDATE')
                     OR has_table_privilege(:'role', format('%I.%I', schemaname, tablename), 'DELETE')
                     OR has_table_privilege(:'role', format('%I.%I', schemaname, tablename), 'TRUNCATE'))
                   AND schemaname NOT LIKE 'pg\_%' AND schemaname <> 'information_schema';
SQL
    } | if [ "$DRY" = 1 ]; then
        printf '+ [psql] ssh %s %s <<SQL\n' "$SSH_HOST" "$(psql_cmd "$d")"; sed 's/^/    /'; echo '  SQL'
    else
        remote "$(psql_cmd "$d")"
    fi
done

# --- SeaweedFS: read-only identity -----------------------------------------------------------------------------------
HAS_ID=$(remote "sudo -n python3 -c 'import json,sys; d=json.load(open(\"/opt/seaweedfs/s3.json\")); print(sum(i.get(\"name\")==sys.argv[1] for i in d.get(\"identities\",[])))' $NAME")
echo "   identity $NAME exists: $HAS_ID"
AK=""; SK=""
if [ "$HAS_ID" = 0 ]; then
    AK="$(secret_get "$K_AK")"; SK="$(secret_get "$K_SK")"
    if [ -z "$AK" ] || [ -z "$SK" ]; then
        AK="$(gen 20 | tr '[:lower:]' '[:upper:]')"; SK="$(gen 40)"
        secret_put "$K_AK" "$AK"
        secret_put "$K_SK" "$SK"
    fi
fi
[ "$DRY" = 1 ] && { AK='<masked>'; SK='<masked>'; }
ACTIONS=""
for b in "${BUCKETS[@]}"; do ACTIONS+="Read:$b List:$b "; done
say "s3.json: identity $NAME with only [${ACTIONS% }] (backup s3.json.bak-<ts> first when it changes), then reload"
# Remote python reads the keys from stdin (never argv; empty lines when the identity exists). s3.json is bind-mounted
# as a single file into the container, so it is rewritten IN PLACE (r+, truncate): a rename would leave the container
# on the old inode. Exit 3 = nothing changed (no reload needed).
set +e
printf '%s\n%s\n' "$AK" "$SK" | mutate "set identity" "sudo -n python3 -c '
import json, shutil, sys, time
name, actions = sys.argv[1], sys.argv[2:]
keys = sys.stdin.read().split()
p = \"/opt/seaweedfs/s3.json\"
d = json.load(open(p))
ids = d.setdefault(\"identities\", [])
cur = [i for i in ids if i.get(\"name\") == name]
if cur:
    if sorted(cur[0].get(\"actions\", [])) == sorted(actions):
        sys.exit(3)
    cur[0][\"actions\"] = actions
else:
    if len(keys) != 2:
        sys.exit(\"no keys on stdin for a new identity\")
    ids.append({\"name\": name, \"credentials\": [{\"accessKey\": keys[0], \"secretKey\": keys[1]}], \"actions\": actions})
shutil.copy2(p, p + \".bak-\" + time.strftime(\"%Y%m%dT%H%M%S\"))
with open(p, \"r+\") as f:
    f.write(json.dumps(d, indent=2) + \"\\n\"); f.truncate()
' $NAME $ACTIONS"
rc=$?
set -e
if [ "$rc" = 3 ]; then
    echo "   identity $NAME already has exactly these actions: no reload"
elif [ "$rc" != 0 ]; then
    echo "s3.json update failed (exit $rc)" >&2; exit 1
else
    # Same reload as provision_domain.sh: SIGHUP makes weed (PID 1) reread -s3.config. If the key is refused afterwards,
    # restart seaweedfs in a quiet window (`sudo docker compose -f /opt/seaweedfs/docker-compose.yml restart seaweedfs`).
    mutate "reload s3 config" "sudo -n docker kill -s HUP $SW" </dev/null
fi

if [ "$DRY" = 1 ]; then
    say "dry run: nothing changed"
else
    say "done. Next: python3 deploy/notebooks_env.py (writes deploy/notebooks.env from $SECRETS), then the write check in deploy/README.md"
fi
