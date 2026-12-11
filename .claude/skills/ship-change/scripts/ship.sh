#!/usr/bin/env bash
# Helpers for the ship-change skill (stock-lake). Read-only unless a flag says otherwise; see --help.
set -euo pipefail

usage() {
  cat <<'EOF'
ship.sh: take work from the shared stock-lake checkout to a branch, test it, sync main after a merge.
Run it from inside the checkout (or a worktree: `paths` and `branch` act on the tree you are in).

  ship.sh paths [PATHSPEC...]
      Grouped `git status` of this tree (modified / deleted / untracked) with mtime and size. Flags FORBIDDEN
      paths (.env, private_notes/, local .claude/ state, data/) and files that need Git LFS. Read-only.

  ship.sh branch NAME PATH... (-m MSG | -F FILE) [--base REF] [--push] [--force] [--no-fetch]
                 [--allow-big] [--allow-base-drift]
      One commit from a temporary index: BASE (default origin/main, fetched first) plus the working copies of
      PATH... (directories and deletions too). Never touches the checkout's index, HEAD or branch. Refuses
      forbidden paths, *.duckdb/*.parquet/>10 MB files that LFS does not cover (--allow-big overrides) and
      PATHs that changed between HEAD and BASE (the working copy would revert them: sync main, or --base
      HEAD; --allow-base-drift when the working copies already hold BASE's version). Scans the added lines for
      .env values (prints key names only; a hit exits 3). Prints the commit. Pushes to origin NAME only with
      --push (--force = --force-with-lease).

  ship.sh export-test COMMIT [--keep] [--venv-sync] [-- PYTEST_ARGS...]
      `git archive COMMIT` into a scratch dir outside the repo (no .env anywhere above it, so nothing can
      attach the prod lake), run pytest there with the main checkout's venv and DUCKDB_MEMORY_LIMIT=2GB, print
      the failures and the summary line; exit code = pytest's. --venv-sync: build the export's own venv with
      `uv sync --locked` first (dependency bumps). Log: $TMPDIR/ship-export-<commit>.log.

  ship.sh sync-main [--yes] [--from REF] [--no-fetch] [--restart-workers]
      After a PR merged: move the main checkout to origin/main and bring its files up to it. Prints the plan;
      does it only with --yes, holding data/maintain.lock (no maintenance pass mid-swap): git reset --mixed
      origin/main; check out every changed path whose working copy still equals the old commit (pyproject.toml,
      uv.lock, .gitignore included); remove deleted paths; leave paths with someone's uncommitted edits alone;
      when a uv.lock changed: stop the main checkout's workers, uv sync --locked --inexact (root and/or
      backtest/), restart them with their old command lines and logs; import check; `lake deploy` (views and
      table/column comments become this release; a failure warns, never aborts); restart duckpond when
      root code changed and Optlab (:8600, after a frontend build if needed) when backtest/ code changed.
      Refuses while morning/nightly/weekly/option_snapshots.sh, derive, backfill, build_gold or build_iv_daily
      run. --from REF: classify REF..HEAD (the pointer already moved, files maybe not). --restart-workers:
      also restart the nohup workers so they load the new code. Prints the derive/check_data steps to run.

  ship.sh prune [--yes] [--no-fetch]
      List local and origin branches whose content is already on main (tree equal to a main commit, or merging
      them into main changes nothing). Skips main, branches checked out in a worktree, and branches with an
      open PR. Deletes them (git branch -D, git push origin --delete) only with --yes.
EOF
}

die() { echo "ship.sh: $*" >&2; exit 1; }
short() { git rev-parse --short "$1"; }

TOP=$(git rev-parse --show-toplevel 2>/dev/null) || die "run inside the stock-lake checkout or one of its worktrees"
MAIN=$(dirname "$(git -C "$TOP" rev-parse --path-format=absolute --git-common-dir)")
PY="$MAIN/.venv/bin/python"
BIG=$((10 * 1024 * 1024))
TMPROOT=${TMPDIR:-/tmp}

# Why a path must never be committed (empty = fine).
forbidden() {
  local p=${1%/} b=${1%/}
  b=${b##*/}
  if [[ $b == .env || ($b == .env.* && $b != .env.example) ]]; then echo "secrets file"; return; fi
  case "$p" in
    private_notes | private_notes/*) echo "another session's folder" ;;
    .claude/skills | .claude/skills/* | .claude/hooks | .claude/hooks/* | .claude/settings.json) ;;
    .claude | .claude/*) echo "local Claude state" ;;
    data | data/* | .venv | .venv/* | */.venv | */.venv/* | */node_modules/*) echo "data or environment dir" ;;
  esac
}

lfs_ok() { [[ $(git check-attr filter -- "$1" 2>/dev/null) == *": filter: lfs" ]]; }
needs_lfs() { [[ $1 == *.duckdb || $1 == *.parquet || $1 == *.arrow || $1 == *.feather ]] || (($2 > BIG)); }

# ---------------------------------------------------------------- paths
describe() {
  local tag=$1 p=$2 size=0 mt=- label=$2 n f
  local -a flags=()
  local why
  why=$(forbidden "$p")
  [[ -z $why ]] || flags+=("FORBIDDEN: $why")
  if [[ -d $p && ! -L $p ]]; then
    n=$(find "$p" -type f | wc -l)
    size=$(du -sb "$p" | cut -f1)
    mt=$(find "$p" -type f -printf '%TY-%Tm-%Td %TH:%TM\n' | sort | tail -n 1)
    label="$p ($n files)"
    if [[ -z $why ]]; then
      while IFS= read -r -d '' f; do
        lfs_ok "$f" || flags+=("NEEDS LFS: $f")
      done < <(find "$p" -type f \( -size +10M -o -name '*.duckdb' -o -name '*.parquet' \) -print0)
    fi
  elif [[ -e $p || -L $p ]]; then
    size=$(stat -c %s "$p")
    mt=$(date -r "$p" '+%F %H:%M')
    if lfs_ok "$p"; then flags+=("LFS"); elif needs_lfs "$p" "$size"; then flags+=("NEEDS LFS"); fi
  fi
  printf '  %-2s %-16s %6s  %s' "$tag" "$mt" "$(numfmt --to=iec "$size")" "$label"
  ((${#flags[@]} == 0)) || printf '   [%s]' "$(IFS=';'; echo "${flags[*]}")"
  printf '\n'
}

cmd_paths() {
  cd "$TOP"
  local head om e xy p
  head=$(short HEAD)
  om=$(short origin/main 2>/dev/null || echo '?')
  echo "tree $TOP"
  echo "HEAD $head, origin/main $om$([[ $head == "$om" ]] && echo ' (same)' || echo ' (DIFFERENT: run sync-main, or build with --base HEAD)')"
  local -a mod=() del=() unt=()
  while IFS= read -r -d '' e; do
    xy=${e:0:2} p=${e:3}
    if [[ $xy == '??' ]]; then unt+=("$p")
    elif [[ -e $p || -L $p ]]; then mod+=("$p")
    else del+=("$p"); fi
  done < <(git status --porcelain=v1 -z --no-renames -- "$@")
  echo "Modified (tracked): ${#mod[@]}"
  for p in "${mod[@]}"; do describe M "$p"; done
  echo "Deleted (tracked): ${#del[@]}"
  for p in "${del[@]}"; do describe D "$p"; done
  echo "Untracked: ${#unt[@]}"
  for p in "${unt[@]}"; do describe '??' "$p"; done
  echo "Commit only your own paths; list anyone else's (see mtimes) and ask. FORBIDDEN never goes in a commit."
}

# ---------------------------------------------------------------- secret scan
SCAN_PY=$(cat <<'PY'
import sys
vals = {}
for path in sys.argv[1:]:
    for line in open(path, encoding='utf-8', errors='replace'):
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        k, v = line.split('=', 1)
        k, v = k.removeprefix('export ').strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in '"\'':
            v = v[1:-1]
        # Only values that can be secrets: secret-looking key names, or long mixed letter+digit strings.
        # Plain settings (a feed name like "indicative", a region) appear in docs and are not secrets.
        secretish = any(s in k.upper() for s in ('KEY', 'SECRET', 'TOKEN', 'PASS', 'PWD', 'PG', 'DSN', 'AUTH', 'CRED'))
        randomish = len(v) >= 16 and any(c.isdigit() for c in v) and any(c.isalpha() for c in v)
        if len(v) >= 8 and not v.isdigit() and v.lower() not in ('true', 'false') and (secretish or randomish):
            vals.setdefault(v, k)
hits, path = set(), '?'
for line in sys.stdin:
    if line.startswith('+++ '):
        path = line[6:].rstrip('\n') if line.startswith('+++ b/') else line[4:].rstrip('\n')
    elif line.startswith('+'):
        hits.update((k, path) for v, k in vals.items() if v in line)
for k, p in sorted(hits):
    print(f'  value of .env key {k} appears in {p}')
print(f'secret scan: {len(vals)} .env values checked, {len(hits)} hits', file=sys.stderr)
sys.exit(1 if hits else 0)
PY
)

secret_scan() {  # $1 base, $2 commit: exit 1 when an added line holds a .env value (never printed)
  local -a envs=()
  local f
  for f in "$MAIN/.env" "$MAIN/backtest/.env"; do [[ -f $f ]] && envs+=("$f"); done
  if ((${#envs[@]} == 0)); then echo "secret scan: no .env files found, skipped" >&2; return 0; fi
  git diff --no-color --no-ext-diff -U0 "$1" "$2" | python3 -c "$SCAN_PY" "${envs[@]}"
}

# ---------------------------------------------------------------- branch
cmd_branch() {
  local name='' base=origin/main push=0 force=0 fetch=1 allow_big=0 allow_drift=0
  local -a msg=() paths=()
  while (($#)); do
    case $1 in
      -m) msg+=(-m "$2"); shift 2 ;;
      -F) msg+=(-F "$2"); shift 2 ;;
      --base) base=$2; shift 2 ;;
      --push) push=1; shift ;;
      --force) force=1; shift ;;
      --no-fetch) fetch=0; shift ;;
      --allow-big) allow_big=1; shift ;;
      --allow-base-drift) allow_drift=1; shift ;;
      --) shift; paths+=("$@"); break ;;
      -*) die "branch: unknown option $1" ;;
      *) if [[ -z $name ]]; then name=$1; else paths+=("$1"); fi; shift ;;
    esac
  done
  [[ -n $name && ${#paths[@]} -gt 0 ]] || die "usage: branch NAME PATH... -m MSG (see --help)"
  ((${#msg[@]})) || die "branch: give the message with -m or -F (end it with the attribution lines your environment gives)"
  git check-ref-format --branch "$name" >/dev/null 2>&1 || die "bad branch name: $name"
  [[ $name != main && $name != master ]] || die "refusing to build a commit for branch $name"
  cd "$TOP"
  if ((fetch)) && [[ $base == origin/* ]]; then git fetch --quiet origin; fi
  local base_c head_c drift
  base_c=$(git rev-parse --verify -q "$base^{commit}") || die "unknown base: $base"
  head_c=$(git rev-parse HEAD)
  if [[ $base_c != "$head_c" ]] && ((!allow_drift)); then
    drift=$(git diff --name-only "$head_c" "$base_c" -- "${paths[@]}")
    [[ -z $drift ]] || die "these paths changed between HEAD ($(short HEAD)) and $base; the working copies would carry them into a commit on $base (reverting or duplicating them):
$(sed 's/^/  /' <<<"$drift")
Run sync-main first, or build on --base HEAD (GitHub merges it 3-way), or --allow-base-drift if the working copies already hold $base's version."
  fi

  local idx
  idx=$(mktemp -u "$TMPROOT/ship-index.XXXXXX")
  # shellcheck disable=SC2064
  trap "rm -f -- '${idx:?}' '${idx:?}.lock'" EXIT
  GIT_INDEX_FILE=$idx git read-tree "$base_c"
  GIT_INDEX_FILE=$idx git add -- "${paths[@]}"

  local st p why blob sz bad=0 n=0
  local -a lines=()
  while IFS= read -r -d '' st && IFS= read -r -d '' p; do
    n=$((n + 1))
    lines+=("  $st  $p")
    why=$(forbidden "$p")
    if [[ -n $why ]]; then echo "FORBIDDEN  $p ($why)" >&2; bad=1; fi
    [[ $st == D ]] && continue
    blob=$(GIT_INDEX_FILE=$idx git rev-parse ":$p")
    sz=$(git cat-file -s "$blob")
    if ! lfs_ok "$p" && needs_lfs "$p" "$sz" && ((!allow_big)); then
      echo "NEEDS LFS  $p ($(numfmt --to=iec "$sz")): add a pattern to .gitattributes (git lfs track) in this commit, or --allow-big" >&2
      bad=1
    fi
  done < <(GIT_INDEX_FILE=$idx git diff --cached -z --no-renames --name-status "$base_c")
  ((n)) || die "nothing to commit: the PATHs equal $base"
  ((bad == 0)) || die "fix the paths above; nothing was committed"

  local tree commit
  tree=$(GIT_INDEX_FILE=$idx git write-tree)
  commit=$(git commit-tree "$tree" -p "$base_c" "${msg[@]}")
  echo "commit $commit"
  echo "  on $base ($(short "$base_c")), $n paths:"
  printf '%s\n' "${lines[@]}"
  if ! secret_scan "$base_c" "$commit"; then
    echo "NOT pushed: a .env value is in the diff (key names above). Remove it and rebuild." >&2
    exit 3
  fi
  local bname=${base#origin/}
  [[ $base == origin/* ]] || bname=main
  if ((push)); then
    if ((force)); then git push --force-with-lease="refs/heads/$name" origin "$commit:refs/heads/$name"
    else git push origin "$commit:refs/heads/$name"; fi
    echo "pushed to origin/$name"
  else
    echo "not pushed. Next:"
    echo "  $0 export-test $(short "$commit")"
    echo "  git push origin $commit:refs/heads/$name"
  fi
  echo "  gh pr create --base $bname --head $name --title '...' --body-file <file>"
}

# ---------------------------------------------------------------- export-test
cmd_export_test() {
  local commit='' keep=0 vsync=0
  local -a extra=()
  while (($#)); do
    case $1 in
      --keep) keep=1; shift ;;
      --venv-sync) vsync=1; shift ;;
      --) shift; extra=("$@"); break ;;
      -*) die "export-test: unknown option $1" ;;
      *) [[ -z $commit ]] || die "export-test: one COMMIT only"; commit=$1; shift ;;
    esac
  done
  [[ -n $commit ]] || die "usage: export-test COMMIT"
  local c root dir d log py=$PY rc
  c=$(git -C "$TOP" rev-parse --verify -q "$commit^{commit}") || die "unknown commit: $commit"
  root=$(realpath "$TMPROOT")
  case "$root/" in "$MAIN"/*) die "TMPDIR ($root) is inside the repo: load_dotenv would walk up to its .env" ;; esac
  d=$root
  while [[ $d != / ]]; do
    [[ ! -e $d/.env ]] || die "$d/.env exists above the export dir: load_dotenv would find it. Set TMPDIR elsewhere."
    d=$(dirname "$d")
  done
  dir=$(mktemp -d "$root/ship-export.XXXXXX")
  log="$root/ship-export-${c:0:12}.log"
  git -C "$TOP" archive "$c" | tar -x -C "$dir"
  echo "export $(short "$c") -> $dir ($(find "$dir" -type f | wc -l) files); log $log"
  if ((vsync)); then
    (cd "$dir" && UV_PROJECT_ENVIRONMENT="$dir/.venv" uv sync --locked --quiet) || die "uv sync --locked failed in $dir"
    py="$dir/.venv/bin/python"
  elif ! git -C "$TOP" diff --quiet HEAD "$c" -- pyproject.toml uv.lock; then
    echo "note: pyproject.toml/uv.lock differ from HEAD, the main venv may not match: rerun with --venv-sync"
  fi
  set +e
  (cd "$dir" && DUCKDB_MEMORY_LIMIT=${DUCKDB_MEMORY_LIMIT:-2GB} "$py" -m pytest -q -p no:cacheprovider "${extra[@]}") >"$log" 2>&1
  rc=$?
  set -e
  grep -E '^(FAILED|ERROR) ' "$log" | head -n 30 || true
  tail -n 1 "$log"
  if ((keep)); then echo "kept $dir"; else rm -rf -- "${dir:?}"; fi
  return "$rc"
}

# ---------------------------------------------------------------- sync-main
busy_jobs() {  # scheduled scripts, long lake writers and active Dagster runs that a swap must not cut under
  ps -ww -eo pid=,args= | awk '
    $3 ~ /(^|\/)scripts\/(morning|nightly|weekly|option_snapshots)\.sh$/ ||
    $3 ~ /(^|\/)scripts\/(derive|backfill|build_gold|build_iv_daily)\.py$/ { print "  " $0 }'
  # Dagster runs (QUEUED/STARTING/STARTED; GraphQL on :3070, 3 s timeout, nothing if Dagster is down). A run's
  # container runs the code baked into its image, not this checkout, so only the short, time-critical jobs block a
  # sync (morning: open interest is lost if it fails; option_snapshots: a 15:00-16:59 window). Long runs (weekly,
  # nightly, backfill, maintenance, web) would block for hours; they are listed by dagster_notes instead.
  # deploy/release.sh restarts the code servers, which fails runs in flight: it has no guard, so release only once
  # `dagster_state.py --busy` lists nothing.
  local ds="$TOP/stock_lake/ops/dagster_state.py"
  [[ -f $ds ]] || ds="$MAIN/stock_lake/ops/dagster_state.py"
  [[ ! -f $ds ]] || "$PY" "$ds" --busy 2>/dev/null | grep -E 'dagster run (morning|option_snapshots) ' || true
}

dagster_notes() {  # active Dagster runs that do not block a sync (see busy_jobs)
  local ds="$TOP/stock_lake/ops/dagster_state.py"
  [[ -f $ds ]] || ds="$MAIN/stock_lake/ops/dagster_state.py"
  [[ ! -f $ds ]] || "$PY" "$ds" --busy 2>/dev/null | grep -vE 'dagster run (morning|option_snapshots) ' || true
}

main_workers() {  # pids of pipeline.py workers running from the main checkout
  local pid
  for pid in $(ps -ww -eo pid=,args= | awk '$2 ~ /(^|\/)python[0-9.]*$/ && $3 == "pipeline.py" && $4 == "worker" { print $1 }'); do
    [[ $(readlink "/proc/$pid/cwd" 2>/dev/null) == "$MAIN" ]] && echo "$pid"
  done
  return 0
}

window_warnings() {  # cron starts in the next 20 min (ET)
  local dow hh mm now
  read -r dow hh mm < <(TZ=America/New_York date '+%u %H %M')
  now=$((10#$hh * 60 + 10#$mm))
  local spec days start name left
  for spec in "12345 545 morning.sh" "12345 930 option_snapshots.sh" "12345 1265 nightly.sh" "6 365 weekly.sh"; do
    read -r days start name <<<"$spec"
    left=$((start - now))
    if [[ $days == *"$dow"* ]] && ((left >= 0 && left <= 20)); then echo "  $name starts in $left min (ET)"; fi
  done
  return 0
}

wait_http() {  # $1 url, $2 seconds
  local i code
  for ((i = 0; i < $2; i += 2)); do
    code=$(curl -s -o /dev/null -m 5 -w '%{http_code}' "$1" || true)
    [[ $code == 200 ]] && { echo "  $1 -> 200"; return 0; }
    sleep 2
  done
  echo "  $1 did not answer 200 within $2 s (last: ${code:-none})"
  return 1
}

cmd_sync_main() {
  local yes=0 fetch=1 from='' rw=0
  while (($#)); do
    case $1 in
      --yes) yes=1; shift ;;
      --from) from=$2; shift 2 ;;
      --no-fetch) fetch=0; shift ;;
      --restart-workers) rw=1; shift ;;
      *) die "sync-main: unknown argument $1" ;;
    esac
  done
  cd "$MAIN"
  ((fetch)) && git fetch --quiet origin
  local head new old
  head=$(git rev-parse HEAD)
  new=$(git rev-parse origin/main)
  old=$head
  if [[ -n $from ]]; then
    [[ $head == "$new" ]] || die "--from is for a pointer that already moved: HEAD must equal origin/main"
    old=$(git rev-parse --verify -q "$from^{commit}") || die "unknown ref: $from"
  fi
  git merge-base --is-ancestor "$head" "$new" || die "HEAD $(short "$head") is not an ancestor of origin/main: commits on local main? Stop and ask."
  echo "main checkout $MAIN"
  echo "HEAD $(short "$head") -> origin/main $(short "$new")$([[ $head == "$new" ]] && echo ' (pointer already there)')"
  if [[ $old == "$new" ]]; then
    echo "nothing to do: the checkout is at origin/main. (--from REF re-checks the files of an earlier pointer move.)"
    return 0
  fi
  git log --oneline "$old..$new" | sed 's/^/  /'

  local st p nb ob wb
  local -a all=() co=() rmv=() same=() mine=()
  while IFS= read -r -d '' st && IFS= read -r -d '' p; do
    all+=("$p")
    nb=$(git rev-parse -q --verify "$new:$p" 2>/dev/null || true)
    ob=$(git rev-parse -q --verify "$old:$p" 2>/dev/null || true)
    if [[ -d $p && ! -L $p ]]; then wb=dir
    elif [[ -e $p || -L $p ]]; then wb=$(git hash-object --path="$p" -- "$p")
    else wb=''; fi
    if [[ $wb == "$nb" ]]; then same+=("$p")
    elif [[ $wb == "$ob" ]]; then if [[ -z $nb ]]; then rmv+=("$p"); else co+=("$p"); fi
    else mine+=("$p"); fi
  done < <(git diff -z --no-renames --name-status "$old" "$new")

  local root_lock=0 bt_lock=0 dp=0 ol=0 fe=0 gold=0 views=0 results=0 code=0
  for p in "${all[@]}"; do
    case $p in
      pyproject.toml | uv.lock) root_lock=1 ;;
      backtest/pyproject.toml | backtest/uv.lock) bt_lock=1 ;;
    esac
    case $p in
      backtest/webapp/frontend/*) fe=1; ol=1 ;;
      backtest/results/*) results=1 ;;
      backtest/optlab/* | backtest/webapp/* | backtest/lakeread.py) ol=1 ;;
      stock_lake/*.py) dp=1; code=1 ;;   # the package (stock_lake/<group>/x.py too: case * spans /)
      */*) ;;
      *.py) dp=1; code=1 ;;
    esac
    case $p in
      activity.py | market_gold.py | minute_gold.py | cik_lineage.py | resolve_events.py | option_successors.py | events.py | \
        gold_build.py | sqlparts.py | scripts/derive.py | scripts/build_gold.py | scripts/build_iv_daily.py | \
        stock_lake/gold/*.py | stock_lake/core/gold_build.py | stock_lake/core/sqlparts.py | \
        stock_lake/ops/derive.py | stock_lake/ops/build_gold.py | stock_lake/ops/build_iv_daily.py) gold=1 ;;
    esac
    case $p in
      lake_views.py | contracts.py | lake_docs.py | lake.py | stock_lake/core/lake_views.py | stock_lake/core/contracts.py | \
        stock_lake/core/lake_docs.py | stock_lake/core/lake.py | stock_lake/core/table_docs/*) views=1 ;;
    esac
  done
  ((root_lock)) && dp=1
  ((bt_lock)) && ol=1
  local bumps='' lv_old lv_new
  for p in "${all[@]}"; do  # LOGIC_VERSION = 1 or = {...} differs: that gold table rebuilds in full
    [[ $p == *.py ]] || continue
    lv_old=$(git show "$old:$p" 2>/dev/null | grep -zoP 'LOGIC_VERSION\s*=\s*(\{[^}]*\}|\d+)' | tr -d '\0' || true)
    lv_new=$(git show "$new:$p" 2>/dev/null | grep -zoP 'LOGIC_VERSION\s*=\s*(\{[^}]*\}|\d+)' | tr -d '\0' || true)
    [[ $lv_old == "$lv_new" ]] || bumps+="$p "
  done

  echo "files changed by the merge: ${#all[@]}"
  echo "  check out (working copy = old version): ${#co[@]}"; for p in "${co[@]}"; do echo "    $p"; done
  echo "  remove (deleted on main): ${#rmv[@]}"; for p in "${rmv[@]}"; do echo "    $p"; done
  echo "  already the merged version: ${#same[@]}"
  echo "  LEFT ALONE, differs from both old and new (someone's uncommitted edits; ask the owner): ${#mine[@]}"
  for p in "${mine[@]}"; do echo "    $p"; done

  local -a workers=()
  mapfile -t workers < <(main_workers)
  local stopw=0
  ((root_lock || rw)) && ((${#workers[@]})) && stopw=1
  echo "dependencies:"
  ((root_lock)) && echo "  root uv.lock/pyproject changed: stop workers, uv sync --locked --inexact, restart workers"
  ((bt_lock)) && echo "  backtest/uv.lock changed: cd backtest && uv sync --locked --inexact, restart Optlab"
  ((root_lock || bt_lock)) || echo "  unchanged"
  echo "processes:"
  if ((${#workers[@]})); then
    if ((stopw)); then echo "  workers to stop and restart: ${workers[*]}"
    elif ((code)); then echo "  workers ${workers[*]} keep running the old code until restarted (--restart-workers)"
    else echo "  workers ${workers[*]}: no root code changed"; fi
  fi
  ((dp)) && echo "  duckpond: restart (root code or lock changed)"
  ((fe)) && echo "  Optlab frontend: npm run build (flock /tmp/optlab-build.lock)"
  ((ol)) && echo "  Optlab :8600: restart (flock -o /tmp/optlab-restart2.lock)"
  ((dp || ol || ${#workers[@]})) || echo "  none"

  local busy warn
  busy=$(busy_jobs)
  warn=$(window_warnings)
  [[ -z $busy ]] || { echo "BUSY (sync refused until these finish):"; echo "$busy"; }
  local notes; notes=$(dagster_notes)
  [[ -z $notes ]] || { echo "note: Dagster runs in progress (they run their image's code; not blocking):"; echo "$notes"; }
  [[ -z $warn ]] || { echo "quiet-window warning:"; echo "$warn"; }

  if ((!yes)); then
    echo "plan only. Rerun with --yes to do it."
    after_steps "$gold" "$views" "$bumps" "$results"
    return 0
  fi
  [[ -z $busy ]] || die "refusing: scheduled jobs or lake writers are running (above)"

  mkdir -p "$MAIN/data"
  exec 9>>"$MAIN/data/maintain.lock"
  echo "taking data/maintain.lock (waits for a running maintenance pass, up to 30 min)..."
  flock -w 1800 9 || die "data/maintain.lock still held after 30 min"
  if [[ $head != "$new" ]]; then git reset --mixed -q "$new"; echo "reset --mixed to $(short "$new")"; fi
  if ((${#co[@]})); then git checkout "$new" -- "${co[@]}"; echo "checked out ${#co[@]} paths"; fi
  local d
  for p in "${rmv[@]}"; do
    rm -f -- "$MAIN/${p:?}"
    d=$(dirname "$p")
    [[ $d == . ]] || rmdir -p --ignore-fail-on-non-empty -- "$d" 2>/dev/null || true
  done
  ((${#rmv[@]} == 0)) || echo "removed ${#rmv[@]} paths"

  local -a restart=()
  local pid i
  if ((stopw)); then
    for pid in "${workers[@]}"; do
      local out cmd
      out=$(readlink "/proc/$pid/fd/1" 2>/dev/null || true)
      [[ -f $out ]] || out="$MAIN/data/logs/worker.log"
      cmd=$(xargs -0 printf '%q ' <"/proc/$pid/cmdline")
      restart+=("$out"$'\t'"$cmd")
      kill -TERM "$pid" 2>/dev/null || true
    done
    for pid in "${workers[@]}"; do
      for ((i = 0; i < 120; i++)); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
      if kill -0 "$pid" 2>/dev/null; then
        printf 'restart by hand later:\n'; printf '  %s\n' "${restart[@]}"
        die "worker $pid still alive after 120 s; stopping before uv sync"
      fi
    done
    echo "stopped ${#workers[@]} workers (their running jobs are reclaimed when the 30-min lease expires)"
  fi
  if ((root_lock)); then (cd "$MAIN" && uv sync --locked --inexact) || die "uv sync failed in $MAIN (workers stopped: ${restart[*]:-none})"; fi
  if ((bt_lock)); then (cd "$MAIN/backtest" && uv sync --locked --inexact) || die "uv sync failed in backtest/"; fi
  local import_ok=1
  if (cd "$MAIN" && "$PY" -c 'import lake, contracts, lake_docs, lake_views, sqlparts, gold_build'); then
    echo "import check OK"
  else
    import_ok=0
    echo "IMPORT CHECK FAILED: fix main now (workers, derive and lake deploy import this tree)" >&2
  fi
  # Views and table/column comments reach the shared lake only through `lake deploy` (writers sync them only when
  # their release hash is the newest lake_releases row). A failed deploy leaves the old release live: warn, go on.
  if ((import_ok)); then
    if (cd "$MAIN" && "$PY" -m stock_lake.cli deploy 2>&1); then
      echo "lake deploy OK"
    else
      echo "!! LAKE DEPLOY FAILED: views/comments still the previous release; rerun: cd $MAIN && .venv/bin/python -m stock_lake.cli deploy" >&2
    fi
  fi
  flock -u 9
  exec 9>&-
  echo "released data/maintain.lock"
  ((import_ok)) || { printf 'workers not restarted:\n'; printf '  %s\n' "${restart[@]:-none}"; exit 1; }

  local line out cmd
  for line in "${restart[@]}"; do
    out=${line%%$'\t'*} cmd=${line#*$'\t'}
    (cd "$MAIN" && eval "nohup $cmd" >>"$out" 2>&1 </dev/null &)
    echo "restarted: $cmd>> $out"
  done
  if ((dp)); then
    pkill -f '^\.venv/bin/python duckpond\.py$' || true
    # A duckpond started another way (absolute path, other session) escapes the pattern and keeps the port: the
    # new one then dies with "Address already in use" (2026-11-29). Free the port itself before starting.
    fuser -k 8765/tcp >/dev/null 2>&1 || true
    for ((i = 0; i < 20; i++)); do fuser 8765/tcp >/dev/null 2>&1 || break; sleep 1; done
    # Same form as the Optlab restart below: a "(cd && nohup ... &)" subshell kept the caller's stdout open, so
    # sync-main | tail hung after the restart (2026-11-29, PR #44 deploy).
    bash -c "cd '$MAIN' && nohup .venv/bin/python duckpond.py >>data/logs/duckpond.log 2>&1 </dev/null &" >/dev/null 2>&1
    echo "duckpond restarted"
    wait_http http://127.0.0.1:8765/ 60 || echo "!! duckpond is DOWN: see data/logs/duckpond.log"
  fi
  if ((fe)); then
    (cd "$MAIN/backtest/webapp/frontend" && flock /tmp/optlab-build.lock npm run build >/dev/null) && echo "Optlab frontend built" \
      || echo "OPTLAB FRONTEND BUILD FAILED: rerun it by hand (backtest/CLAUDE.md)"
  fi
  if ((ol)); then
    flock -o /tmp/optlab-restart2.lock bash -c "fuser -k 8600/tcp; sleep 1; cd '$MAIN/backtest' || exit 1; nohup uv run python -m webapp.server --port 8600 --host 0.0.0.0 > logs/webapp.log 2>&1 </dev/null &" >/dev/null 2>&1
    # ^ a plain command in the background (not "cd && cmd &", which forks a subshell that keeps the caller's
    #   stdout open until the server exits: sync-main | tail never returned, 2026-11-29)
    echo "Optlab restarted"
    wait_http http://127.0.0.1:8600/api/meta 90 || true
  fi
  after_steps "$gold" "$views" "$bumps" "$results"
}

after_steps() {  # $1 gold changed, $2 views changed, $3 LOGIC_VERSION files, $4 results changed
  echo "then, by hand (writes prod; needs the user's deploy OK):"
  if [[ -n $3 ]]; then echo "  LOGIC_VERSION changed in: $3(a bumped or new table rebuilds in full on the next derive/build_gold)"; fi
  if (($1)) || [[ -n $3 ]]; then echo "  .venv/bin/python scripts/derive.py --only <changed gold step>   (or build_gold.py --tables T [--full])"; fi
  if (($2)); then echo "  views/docs changed: they go live through \`lake deploy\` (sync-main --yes runs it; rerun by hand if it warned)"; fi
  if (($4)); then
    python3 - "$MAIN/backtest/results/webapp" <<'PY' || true
import json, pathlib, sys
d = pathlib.Path(sys.argv[1])
ids = {r['id'] for r in json.load(open(d / 'index.json'))}
runs = {p.stem for p in d.glob('2*.json')}
print(f'  results index: {len(ids)} listed, {len(runs)} run files, {len(runs - ids)} unlisted, {len(ids - runs)} without a file')
PY
  fi
  echo "  .venv/bin/python scripts/check_data.py --quick"
}

# ---------------------------------------------------------------- prune
cmd_prune() {
  local yes=0 fetch=1
  while (($#)); do
    case $1 in
      --yes) yes=1; shift ;;
      --no-fetch) fetch=0; shift ;;
      *) die "prune: unknown argument $1" ;;
    esac
  done
  cd "$MAIN"
  ((fetch)) && git fetch --quiet --prune origin
  local main_tree t c k v ref name why mt gh_ok=1
  main_tree=$(git rev-parse 'origin/main^{tree}')
  local -A trees=() inwt=() openpr=()
  while read -r t c; do [[ -n ${trees[$t]:-} ]] || trees[$t]=$c; done < <(git log --format='%T %h' -n 1000 origin/main)
  while read -r k v; do [[ $k == branch ]] && inwt[${v#refs/heads/}]=1; done < <(git worktree list --porcelain)
  local prs
  if prs=$(gh pr list --state open --limit 200 --json headRefName -q '.[].headRefName' 2>/dev/null); then
    while read -r v; do [[ -z $v ]] || openpr[$v]=1; done <<<"$prs"
  else
    gh_ok=0
    echo "note: gh pr list failed; origin branches are listed but not deleted"
  fi
  local -a del_local=() del_remote=() kept=()
  while read -r ref; do
    case $ref in refs/heads/main | refs/remotes/origin/main | refs/remotes/origin/HEAD) continue ;; esac
    t=$(git rev-parse "$ref^{tree}")
    if [[ -n ${trees[$t]:-} ]]; then why="tree = main ${trees[$t]}"
    else
      mt=$(git merge-tree --write-tree origin/main "$ref" 2>/dev/null | head -n 1 || true)
      if [[ $mt == "$main_tree" ]]; then why="merging it into main changes nothing"
      else kept+=("${ref#refs/}"); continue; fi
    fi
    if [[ $ref == refs/heads/* ]]; then
      name=${ref#refs/heads/}
      if [[ -n ${inwt[$name]:-} ]]; then echo "  keep  $name: merged ($why) but checked out in a worktree"; continue; fi
      echo "  local   $name: $why"
      del_local+=("$name")
    else
      name=${ref#refs/remotes/origin/}
      if [[ -n ${openpr[$name]:-} ]]; then echo "  keep  origin/$name: merged ($why) but has an open PR"; continue; fi
      echo "  origin  $name: $why"
      ((gh_ok)) && del_remote+=("$name")
    fi
  done < <(git for-each-ref --format='%(refname)' refs/heads refs/remotes/origin)
  echo "unmerged (kept): ${#kept[@]}"
  for ref in "${kept[@]}"; do echo "    $ref"; done
  if ((!yes)); then
    echo "would delete ${#del_local[@]} local and ${#del_remote[@]} origin branches; rerun with --yes"
    return 0
  fi
  ((${#del_local[@]} == 0)) || git branch -D -- "${del_local[@]}"
  ((${#del_remote[@]} == 0)) || git push origin --delete "${del_remote[@]}"
  echo "deleted ${#del_local[@]} local and ${#del_remote[@]} origin branches"
}

# ---------------------------------------------------------------- main
case ${1:-} in
  paths) shift; cmd_paths "$@" ;;
  branch) shift; cmd_branch "$@" ;;
  export-test) shift; cmd_export_test "$@" ;;
  sync-main) shift; cmd_sync_main "$@" ;;
  prune) shift; cmd_prune "$@" ;;
  -h | --help | help | '') usage ;;
  *) usage >&2; exit 2 ;;
esac
