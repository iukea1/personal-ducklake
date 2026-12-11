#!/usr/bin/env bash
# Release the lake to the Dagster stack (deploy/README.md).
#
#   deploy/release.sh [SHA|REF] [--dry-run]   # default origin/main (after git fetch)
#   deploy/release.sh --rollback [--dry-run]  # back to every image's <ENV>_PREVIOUS (lake, dagster, collector)
#
# 1. git archive SHA into a scratch dir OUTSIDE the repo (never the shared working tree: it holds other sessions'
#    uncommitted edits).
# 2. docker build every image of IMAGES (dagster versions read from that commit's uv.lock so webserver/daemon match
#    the code servers).
# 3. Read the release's manifest (`python -m lake_dagster.manifest json` inside the new lake image): compose
#    services, op pools, domains.
# 4. `lake deploy --domain D` from the new image for each provisioned domain (views + comments, logged in
#    lake_releases); the first domain (markets) must succeed.
# 5. Concurrency pools from the manifest (dagster.yaml has no per-pool limit key).
# 6. Per stack: record its images in deploy/.env (previous ones kept for --rollback) and `docker compose up -d`:
#    `stack` = code servers, webserver and daemon; `collector` = web-collector, only once its gate vars are set;
#    `sqlui` = sql-ui (the SQL editor, on LAKE_IMAGE), only with SQLUI=1; `workspace` = notebooks + portal (on
#    LAKE_IMAGE), only with WORKSPACE=1 and deploy/notebooks.env (read-only lake credentials) in place.
# 7. Remove release images other than the current and previous ones.
#
# Never prints deploy/.env. Needs: git, docker (group docker), python3 >= 3.11 (tomllib).
set -euo pipefail

DRY=0
ROLLBACK=0
REF=""
for a in "$@"; do
    case "$a" in
        --dry-run) DRY=1 ;;
        --rollback) ROLLBACK=1 ;;
        -h|--help) sed -n '2,23p' "$0"; exit 0 ;;
        -*) echo "unknown option $a" >&2; exit 2 ;;
        *) REF="$a" ;;
    esac
done

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(git -C "$HERE" rev-parse --show-toplevel)"
ENV_FILE="${LAKE_ORCH_ENV:-$REPO/deploy/.env}"
PROJECT=lake-orch

# Images, in build order (lake_dagster/manifest.py IMAGES must match: tests/deploy). BUILD_ARGS names shell variables
# passed as --build-arg NAME=value. Tags are <REPO>:<sha12>; deploy/.env keeps <ENV_VAR> and <ENV_VAR>_PREVIOUS.
#  REPO           DOCKERFILE                  CONTEXT ENV_VAR         STACK     BUILD_ARGS
IMAGES=(
  "lake-markets   deploy/Dockerfile.lake      .       LAKE_IMAGE      stack     LAKE_RELEASE"
  "lake-collector deploy/Dockerfile.collector .       COLLECTOR_IMAGE collector LAKE_RELEASE"
  "lake-dagster   deploy/Dockerfile.dagster   deploy  DAGSTER_IMAGE   stack     DAGSTER_VERSION,DAGSTER_LIBS_VERSION"
)
# Stacks, in roll order. GATE: deploy/.env variables that must all be set before the stack starts ('-' = none).
#  STACK     COMPOSE_FILE                  GATE
STACKS=(
  "stack     deploy/compose.yaml           -"
  "collector deploy/compose.collector.yaml COLLECTOR_KEYS,WEB_INGEST_PG"
  "sqlui     deploy/compose.sqlui.yaml     SQLUI"
  "workspace deploy/compose.workspace.yaml WORKSPACE"
)
COLLECTOR_SERVICES=(web-collector)
# Used only when a release's image predates lake_dagster/manifest.py (rollback to an older image).
LEGACY_SERVICES="markets-code platform-code web-code dagster-webserver dagster-daemon"
LEGACY_POOLS="maintenance=1 gold_writer=1 web_gold=1"
LEGACY_DOMAINS="markets: web:WEB_"

say() { printf '== %s\n' "$*"; }
run() {  # print the command; run it unless --dry-run
    printf '+ %s\n' "$*"
    if [ "$DRY" = 0 ]; then "$@"; fi
}
field() { local -a f=($1); echo "${f[$2]}"; }   # field "ROW" N: the Nth (0-based) column of a table row

# Read / write NAME=value lines of deploy/.env without printing the file.
env_get() {  # env_get NAME [FILE]
    python3 - "${2:-$ENV_FILE}" "$1" <<'PY'
import sys
path, key = sys.argv[1:]
for line in open(path):
    k, sep, v = line.rstrip('\n').partition('=')
    if sep and k.strip() == key:
        print(v.strip())
        break
PY
}
env_set() {  # env_set NAME=value ...  (in place, keeps mode and every other line)
    [ "$#" -gt 0 ] || return 0
    if [ "$DRY" = 1 ]; then
        for kv in "$@"; do printf '+ set %s in %s\n' "$kv" "$ENV_FILE"; done
        return
    fi
    python3 - "$ENV_FILE" "$@" <<'PY'
import sys
path, pairs = sys.argv[1], dict(a.split('=', 1) for a in sys.argv[2:])
lines = open(path).read().splitlines()
out = []
for line in lines:
    k = line.split('=', 1)[0].strip()
    if '=' in line and k in pairs:
        out.append(f'{k}={pairs.pop(k)}')
    else:
        out.append(line)
out += [f'{k}={v}' for k, v in pairs.items()]
with open(path, 'r+') as f:     # rewrite in place: keeps the file's mode (600) and owner
    f.write('\n'.join(out) + '\n')
    f.truncate()
PY
}

[ -f "$ENV_FILE" ] || { echo "missing $ENV_FILE (copy deploy/.env.example; see deploy/README.md)" >&2; exit 1; }
LAKE_REPO="$(env_get LAKE_REPO)"
LAKE_REPO="${LAKE_REPO:-$REPO}"
declare -A OLD NEW
for row in "${IMAGES[@]}"; do OLD[$(field "$row" 3)]="$(env_get "$(field "$row" 3)")"; done

# Manifest of a release: SERVICES, POOLS, DOMAINS (name:env_prefix ...). manifest IMAGE [SRC] [STRICT]: run it in
# IMAGE, with SRC (a source tree) mounted over the image's code when given (--dry-run: the new image is not built
# yet). STRICT=1: a failure aborts (the released tree has lake_dagster/manifest.py); else the LEGACY_* lists apply.
SERVICES=() POOLS=() DOMAINS=()
manifest() {
    local out mount=()
    [ -n "${2:-}" ] && mount=(-v "$2:/src:ro" -w /src -e PYTHONPATH=/src)
    printf '+ docker run --rm --network none %s%s python -m lake_dagster.manifest json\n' "${2:+(-v $2:/src) }" "$1"
    if out="$(docker run --rm --network none --user 1000:1000 "${mount[@]}" "$1" \
                python -m lake_dagster.manifest json 2>/dev/null)"; then
        eval "$(python3 -c '
import json, shlex, sys
m = json.load(sys.stdin)
print("SERVICES=(" + " ".join(map(shlex.quote, m["services"])) + ")")
print("POOLS=(" + " ".join(shlex.quote(f"{k}={v}") for k, v in m["pools"].items()) + ")")
print("DOMAINS=(" + " ".join(shlex.quote(d["name"] + ":" + d["env_prefix"]) for d in m["domains"]) + ")")
' <<<"$out")"
    elif [ "${3:-0}" = 1 ]; then
        echo "python -m lake_dagster.manifest json failed in $1${2:+ (source $2)}" >&2; exit 1
    else
        echo "   (no manifest in $1: the built-in lists of releases before lake_dagster/manifest.py)"
        read -ra SERVICES <<<"$LEGACY_SERVICES"; read -ra POOLS <<<"$LEGACY_POOLS"; read -ra DOMAINS <<<"$LEGACY_DOMAINS"
    fi
    echo "   services ${SERVICES[*]}; pools ${POOLS[*]}; domains ${DOMAINS[*]}"
}

lake_deploy() {  # lake_deploy IMAGE SHA: sync views/comments of every provisioned domain from that image
    local d name prefix first=1
    for d in "${DOMAINS[@]}"; do
        name="${d%%:*}" prefix="${d#*:}"
        if [ "$first" = 0 ] && [ -z "$(env_get "${prefix}DUCKLAKE_PG" "$LAKE_REPO/.env")" ]; then
            echo "   ($name catalog not deployed: ${prefix}DUCKLAKE_PG unset; provision it first, see deploy/README.md)"
            continue
        fi
        local cmd=(docker run --rm --user 1000:1000 --network host -e LAKE_RELEASE="$2"
                   -v "$LAKE_REPO/data:/app/data" -v "$LAKE_REPO/.env:/app/.env:ro"
                   "$1" python -m stock_lake.cli deploy --domain "$name")
        if [ "$first" = 1 ]; then
            run "${cmd[@]}"   # the first domain (markets) must deploy
        else
            printf '+ %s\n' "${cmd[*]}"
            [ "$DRY" = 1 ] || "${cmd[@]}" || echo "   ($name catalog deploy failed: release continues; see deploy/README.md)"
        fi
        first=0
    done
}

set_pools() {  # set_pools DAGSTER_IMAGE
    for p in "${POOLS[@]}"; do
        # `dagster instance concurrency set POOL LIMIT` writes the limit to the instance (Postgres); idempotent.
        run docker run --rm --network host --env-file "$ENV_FILE" "$1" \
            dagster instance concurrency set "${p%%=*}" "${p##*=}"
    done
}

roll_stack() {  # roll_stack STACK DEPLOY_DIR: compose up -d that stack's services from DEPLOY_DIR/<file>
    local row stack file gate g
    for row in "${STACKS[@]}"; do [ "$(field "$row" 0)" = "$1" ] && break; done
    stack="$(field "$row" 0)" file="$2/$(field "$row" 1)" gate="$(field "$row" 2)"
    if [ "$DRY" = 0 ] && [ "$gate" != - ]; then
        for g in ${gate//,/ }; do
            if [ -z "$(env_get "$g")" ]; then
                echo "   ($stack not started: needs ${gate//,/ and } in $ENV_FILE)"
                return
            fi
        done
    fi
    case "$stack" in
        stack)
            run mkdir -p "$LAKE_REPO/data/dagster/compute_logs" "$LAKE_REPO/data/dagster/storage"
            run docker compose -p "$PROJECT" -f "$file" --env-file "$ENV_FILE" up -d --no-build "${SERVICES[@]}"
            run docker compose -p "$PROJECT" -f "$file" --env-file "$ENV_FILE" ps ;;
        collector)
            run docker compose -p "$PROJECT" -f "$file" --env-file "$ENV_FILE" up -d --no-build "${COLLECTOR_SERVICES[@]}" ;;
        sqlui)  # sql-ui runs LAKE_IMAGE (recorded by the stack roll); its notebooks live in data/sqlui
            run mkdir -p "$LAKE_REPO/data/sqlui"
            run docker compose -p "$PROJECT" -f "$file" --env-file "$ENV_FILE" up -d --no-build sql-ui ;;
        workspace)  # notebooks + portal run LAKE_IMAGE; notebooks read the lake ONLY through deploy/notebooks.env
            run mkdir -p "$LAKE_REPO/data/notebooks"
            if [ "$DRY" = 0 ] && [ ! -f "$LAKE_REPO/deploy/notebooks.env" ]; then
                echo "   (workspace not started: no $LAKE_REPO/deploy/notebooks.env; python3 deploy/notebooks_env.py writes it)"
                return
            fi
            run docker compose -p "$PROJECT" -f "$file" --env-file "$ENV_FILE" up -d --no-build notebooks portal ;;
    esac
}

prune_images() {  # keep the images named in deploy/.env (current + previous); rmi of an image a container uses fails
    local row var keep=" " img repos=()
    for row in "${IMAGES[@]}"; do
        var="$(field "$row" 3)"; repos+=("$(field "$row" 0)")
        if [ "$DRY" = 1 ]; then
            keep+="${NEW[$var]:-} ${OLD[$var]} "
        else
            keep+="$(env_get "$var") $(env_get "${var}_PREVIOUS") "
        fi
    done
    for img in $(for r in "${repos[@]}"; do docker images --format '{{.Repository}}:{{.Tag}}' "$r"; done); do
        case "$keep" in *" $img "*) continue ;; esac
        # Only release tags (12 hex chars); hand-built test tags (e.g. :p2test) are left alone.
        [[ "${img##*:}" =~ ^[0-9a-f]{12}$ ]] || continue
        printf '+ docker rmi %s\n' "$img"
        if [ "$DRY" = 0 ]; then docker rmi "$img" >/dev/null || echo "   (kept: still used by a container; prune_run_containers retires those after 24 h)"; fi
    done
}

if [ "$ROLLBACK" = 1 ]; then
    declare -A PREV
    for row in "${IMAGES[@]}"; do
        var="$(field "$row" 3)"; PREV[$var]="$(env_get "${var}_PREVIOUS")"
        if [ -z "${PREV[$var]}" ] && [ "$(field "$row" 4)" = stack ]; then
            echo "no ${var}_PREVIOUS in $ENV_FILE" >&2; exit 1
        fi
    done
    PREV_SHA="$(docker image inspect -f '{{index .Config.Labels "lake.release"}}' "${PREV[LAKE_IMAGE]}" 2>/dev/null || true)"
    say "rollback ${OLD[LAKE_IMAGE]} -> ${PREV[LAKE_IMAGE]} (release ${PREV_SHA:-unknown})"
    manifest "${PREV[LAKE_IMAGE]}"
    lake_deploy "${PREV[LAKE_IMAGE]}" "${PREV_SHA:-${PREV[LAKE_IMAGE]}}"
    for srow in "${STACKS[@]}"; do
        stack="$(field "$srow" 0)" pairs=()
        for row in "${IMAGES[@]}"; do
            var="$(field "$row" 3)"
            [ "$(field "$row" 4)" = "$stack" ] || continue
            if [ -z "${PREV[$var]}" ]; then echo "   (no ${var}_PREVIOUS: $stack keeps ${OLD[$var]:-none})"; continue; fi
            pairs+=("$var=${PREV[$var]}" "${var}_PREVIOUS=${OLD[$var]}")
        done
        [ "${#pairs[@]}" -gt 0 ] || continue
        env_set "${pairs[@]}"
        # The compose files of the checkout; they only name images and mounts, so they serve any release.
        roll_stack "$stack" "$REPO"
    done
    exit 0
fi

# --- release ---------------------------------------------------------------------------------------------------
if [ -z "$REF" ]; then
    run git -C "$REPO" fetch --quiet origin
    REF=origin/main
fi
SHA="$(git -C "$REPO" rev-parse --verify "$REF^{commit}")"
SHORT="${SHA:0:12}"
LAKE_RELEASE="$SHA"
for row in "${IMAGES[@]}"; do NEW[$(field "$row" 3)]="$(field "$row" 0):$SHORT"; done
TAGS=(); for row in "${IMAGES[@]}"; do TAGS+=("${NEW[$(field "$row" 3)]}"); done
say "release $SHA ($REF) -> $(IFS=,; echo "${TAGS[*]}" | sed 's/,/, /g')"

if [ -z "$(docker images -q lake-markets)" ]; then
    echo "   first release on this host: the build cache holds ~21 GB reclaimable; consider 'docker builder prune' first"
fi

SCRATCH="$(mktemp -d "${TMPDIR:-/tmp}/lake-release.XXXXXX")"
trap 'rm -rf "$SCRATCH"' EXIT
case "$SCRATCH" in "$REPO"/*) echo "scratch dir must be outside the repo" >&2; exit 1 ;; esac
printf '+ git archive %s | tar -x -C %s\n' "$SHA" "$SCRATCH"
git -C "$REPO" archive "$SHA" | tar -x -C "$SCRATCH"
chmod 755 "$SCRATCH"   # readable by the container user of the --dry-run manifest

read -r DAGSTER_VERSION DAGSTER_LIBS_VERSION < <(python3 - "$SCRATCH/uv.lock" <<'PY'
import sys, tomllib
pk = {p['name']: p['version'] for p in tomllib.load(open(sys.argv[1], 'rb')).get('package', [])}
print(pk.get('dagster', ''), pk.get('dagster-docker', ''))
PY
)
if [ -z "$DAGSTER_VERSION" ] || [ -z "$DAGSTER_LIBS_VERSION" ]; then
    echo "dagster / dagster-docker not in $SHA's uv.lock" >&2
    [ "$DRY" = 1 ] || exit 1
    DAGSTER_VERSION="<from-uv.lock>"; DAGSTER_LIBS_VERSION="<from-uv.lock>"
fi
for row in "${IMAGES[@]}"; do
    f="$(field "$row" 1)"
    [ -f "$SCRATCH/$f" ] || { echo "$SHA has no $f" >&2; [ "$DRY" = 1 ] || exit 1; }
done
say "dagster $DAGSTER_VERSION, libs $DAGSTER_LIBS_VERSION (from uv.lock)"

for row in "${IMAGES[@]}"; do
    args=()
    for v in $(field "$row" 5 | tr , ' '); do args+=(--build-arg "$v=${!v}"); done
    ctx="$SCRATCH"; [ "$(field "$row" 2)" = . ] || ctx+="/$(field "$row" 2)"
    run docker build -f "$SCRATCH/$(field "$row" 1)" "${args[@]}" \
        --label lake.release="$SHA" -t "${NEW[$(field "$row" 3)]}" "$ctx"
done

say "manifest (services, pools, domains)"
STRICT=0; [ -f "$SCRATCH/lake_dagster/manifest.py" ] && STRICT=1
if [ "$DRY" = 1 ]; then
    # The new image does not exist yet: read the released tree's manifest with the current lake image.
    manifest "${OLD[LAKE_IMAGE]:-${NEW[LAKE_IMAGE]}}" "$SCRATCH" "$STRICT"
else
    manifest "${NEW[LAKE_IMAGE]}" "" "$STRICT"
fi

say "lake deploy (views + comments to the shared catalog)"
lake_deploy "${NEW[LAKE_IMAGE]}" "$SHA"

say "concurrency pools"
set_pools "${NEW[DAGSTER_IMAGE]}"

for srow in "${STACKS[@]}"; do
    stack="$(field "$srow" 0)" prev=() cur=()
    say "roll $stack"
    for row in "${IMAGES[@]}"; do
        var="$(field "$row" 3)"
        [ "$(field "$row" 4)" = "$stack" ] || continue
        if [ "${OLD[$var]}" != "${NEW[$var]}" ]; then prev+=("${var}_PREVIOUS=${OLD[$var]}"); fi
        cur+=("$var=${NEW[$var]}")
    done
    [ "$stack" = stack ] && cur+=("DAGSTER_VERSION=$DAGSTER_VERSION" "DAGSTER_LIBS_VERSION=$DAGSTER_LIBS_VERSION")
    env_set "${prev[@]}"
    env_set "${cur[@]}"
    roll_stack "$stack" "$SCRATCH"
done

say "prune images (keep current + previous)"
prune_images
say "done: UI http://127.0.0.1:3070 (ssh -L 3070:127.0.0.1:3070 from elsewhere)"
