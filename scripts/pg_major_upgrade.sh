#!/usr/bin/env bash
# Upgrade the DuckLake catalog's Postgres to a new major version by dump/restore. The catalog is small (~0.5 MB
# dumped), so this beats pg_upgrade: about 30 s of downtime, and the old data dir stays untouched as the rollback.
# Prod moved 17 -> 19 this way on 2026-11-29 (README "Shared lake").
#
#   sudo scripts/pg_major_upgrade.sh 20 --check   # no downtime: backups + a rehearsal restore into a throwaway 20
#   sudo scripts/pg_major_upgrade.sh 20           # the cutover (stop every DuckDB writer first, see below)
#
# Run on the catalog host (prod: ci-runners) as root. Before the cutover, on the worker host: freeze or stop every
# writer (workers, backfill, morning/nightly/weekly runs) and hold data/maintain.lock (`flock data/maintain.lock
# sleep 3600 &`, release by killing the sleep, not the flock). The script refuses to go on if the catalog changes
# while it dumps. Any failed check after Postgres stops rolls back to the old compose and data dir automatically.
#
# Settings (env), defaults = prod layout:
#   COMPOSE_DIR=/opt/ducklake  CONTAINER=ducklake-postgres-1  BIND_IP=10.0.0.10  HOST_PORT=5432
#   DATA_ROOT=/srv             BACKUP_ROOT=/srv/ducklake-backups  REHEARSAL_PORT=55432
set -euo pipefail
NEW=${1:?usage: pg_major_upgrade.sh MAJOR [--check]}; MODE=${2:-}
D=${COMPOSE_DIR:-/opt/ducklake}; C=${CONTAINER:-ducklake-postgres-1}
IP=${BIND_IP:-10.0.0.10}; PORT=${HOST_PORT:-5432}; RPORT=${REHEARSAL_PORT:-55432}
DATA_ROOT=${DATA_ROOT:-/srv}; BR=${BACKUP_ROOT:-/srv/ducklake-backups}
NEWDIR=$DATA_ROOT/ducklake-pg$NEW
Q="select (select count(*) from ducklake_snapshot), (select max(snapshot_id) from ducklake_snapshot), (select count(*) from ducklake_data_file), (select count(*) from ducklake_delete_file), (select count(*) from ducklake_table), (select count(*) from ducklake_column), (select count(*) from ducklake_view), (select count(*) from pg_tables where schemaname = current_schema())"
log() { echo "== $(date -u +%H:%M:%S) $*"; }
psqlq() { docker exec "${2:-$C}" psql -U ducklake -d ducklake -qAt -c "$1"; }
wait_healthy() {  # $1 container; healthcheck if it has one, else pg_isready
  for _ in $(seq 1 60); do
    h=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$1" 2>/dev/null || true)
    if [ "$h" = healthy ] || { [ "$h" = none ] && docker exec "$1" pg_isready -U ducklake -d ducklake >/dev/null 2>&1; }; then
      sleep 2; return 0
    fi
    sleep 2
  done
  return 1
}
compose() { docker compose -f "$D/docker-compose.yml" "$@"; }
write_compose() {  # $1 = host IP to bind
  cat > "$D/docker-compose.yml" <<EOF
name: $(basename "$D")
services:
  postgres:
    image: postgres:$NEW
    restart: unless-stopped
    env_file: .env
    ports:
      - "$1:$PORT:5432"
    volumes:
      # postgres:18+ images keep data in /var/lib/postgresql/<major>/docker: mount the parent directory.
      - $NEWDIR:/var/lib/postgresql
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U ducklake -d ducklake"]
      interval: 5s
      retries: 10
EOF
  chmod 600 "$D/docker-compose.yml"
}

# -- preflight (both modes) ------------------------------------------------------------------------------------
OLD_IMAGE=$(docker inspect -f '{{.Config.Image}}' "$C")
OLD=${OLD_IMAGE##*:}; OLD=${OLD%%.*}
[ "$NEW" -gt "$OLD" ] 2>/dev/null || { echo "$C runs $OLD_IMAGE: target $NEW must be a newer major"; exit 1; }
OLDDIR=$(docker inspect -f '{{range .Mounts}}{{if eq .Type "bind"}}{{.Source}}{{end}}{{end}}' "$C")
[ -n "$OLDDIR" ] || { echo "no bind-mounted data dir on $C"; exit 1; }
B=$BR/$(date -u +%Y%m%dT%H%M%SZ); mkdir -p "$B"; chmod 700 "$BR" "$B"
docker pull -q "postgres:$NEW" >/dev/null
log "postgres:$OLD ($OLDDIR) -> postgres:$NEW ($NEWDIR); backups in $B"
cp "$D/docker-compose.yml" "$B/docker-compose.pg$OLD.yml"
docker exec "$C" pg_dumpall -U ducklake --globals-only > "$B/globals.sql"
docker exec "$C" pg_dump -U ducklake -d ducklake -Fc > "$B/ducklake-pre.dump"
chmod 600 "$B"/*
log "pre dump $(stat -c %s "$B/ducklake-pre.dump") bytes; live counts $(psqlq "$Q")"

# rehearsal: restore the dump into a throwaway new-major container on localhost and compare counts
R=ducklake-pg$NEW-rehearsal
docker rm -f "$R" >/dev/null 2>&1 || true
docker run -d --name "$R" -e POSTGRES_USER=ducklake -e POSTGRES_DB=ducklake \
  -e POSTGRES_PASSWORD="$(openssl rand -hex 16)" -p "127.0.0.1:$RPORT:5432" "postgres:$NEW" >/dev/null
trap 'docker rm -f "$R" >/dev/null 2>&1 || true' EXIT
wait_healthy "$R" || { echo "rehearsal container did not start"; exit 1; }
docker exec -i "$R" pg_restore -U ducklake -d ducklake --exit-on-error < "$B/ducklake-pre.dump"
REH=$(psqlq "$Q" "$R"); DUMPED=$(docker exec -i "$C" pg_restore --list < "$B/ducklake-pre.dump" | grep -c 'TABLE DATA')
log "rehearsal on postgres:$NEW: restore OK, counts $REH ($DUMPED tables)"
docker rm -f "$R" >/dev/null; trap - EXIT
if [ "$MODE" = --check ]; then log "check only: nothing changed (backups kept in $B)"; exit 0; fi

# -- cutover ---------------------------------------------------------------------------------------------------
[ ! -e "$NEWDIR" ] || [ -z "$(ls -A "$NEWDIR")" ] || { echo "$NEWDIR is not empty; aborting before any change"; exit 1; }
BASE=$(psqlq "$Q"); log "connections: $(psqlq "select count(*) from pg_stat_activity where datname = 'ducklake' and pid <> pg_backend_pid()"); baseline $BASE"
docker exec "$C" pg_dump -U ducklake -d ducklake -Fc > "$B/ducklake-final.dump"; chmod 600 "$B/ducklake-final.dump"
[ "$(psqlq "$Q")" = "$BASE" ] || { echo "catalog changed during the dump: a writer is still running; aborting"; exit 1; }
log "final dump $(stat -c %s "$B/ducklake-final.dump") bytes"

rollback() {
  trap - ERR
  log "ROLLBACK to postgres:$OLD ($OLDDIR untouched)"
  compose down || true
  cp "$B/docker-compose.pg$OLD.yml" "$D/docker-compose.yml"
  compose up -d && wait_healthy "$C" && log "rolled back: $(psqlq 'select version()' | cut -c1-30)"
  exit 1
}
trap rollback ERR                       # from here on, any failure puts the old server back
log "stopping postgres:$OLD"
compose stop
tar -C "$(dirname "$OLDDIR")" -czf "$B/ducklake-pg$OLD-datadir.tgz" "$(basename "$OLDDIR")"; chmod 600 "$B"/*.tgz
log "datadir backup $(stat -c %s "$B/ducklake-pg$OLD-datadir.tgz") bytes"
compose rm -f >/dev/null
mkdir -p "$NEWDIR"
write_compose 127.0.0.1                 # staging: nothing on the LAN can connect while we restore
compose up -d
wait_healthy "$C"
docker exec -i "$C" pg_restore -U ducklake -d ducklake --exit-on-error < "$B/ducklake-final.dump"
psqlq "ANALYZE" >/dev/null
NEWC=$(psqlq "$Q"); log "restored: $NEWC"
[ "$NEWC" = "$BASE" ] || { echo "count mismatch: $BASE vs $NEWC"; false; }
write_compose "$IP"                     # go live
compose up -d
wait_healthy "$C"
[ "$(psqlq "$Q")" = "$BASE" ] || { echo "count mismatch after rebind"; false; }
trap - ERR
log "LIVE on $IP:$PORT: $(psqlq 'select version()' | cut -c1-30)"
log "rollback: cp $B/docker-compose.pg$OLD.yml $D/docker-compose.yml && docker compose -f $D/docker-compose.yml up -d"
log "then on the worker host: release data/maintain.lock, resume writers, restart duckpond and Optlab"
