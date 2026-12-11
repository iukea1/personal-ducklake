#!/usr/bin/env bash
# Worktree helpers for the parallel-build skill (stock-lake). See --help.
set -euo pipefail

usage() {
  cat <<'EOF'
wt.sh: isolated worktrees for parallel build agents, and file-by-file integration against a seed snapshot.
Run from inside the repo. Worktrees go to <main checkout>/.claude/worktrees/NAME (git-excluded).

  wt.sh seed NAME [--from INTEGRATION_WT] [--backtest-env]
      git worktree add --detach .claude/worktrees/NAME. Without --from: at the main checkout's HEAD, clean.
      With --from: at the integration tree's HEAD, then its changed and untracked files are copied in and its
      deletions applied, so the agent starts from the integrated state. --backtest-env symlinks backtest/.env
      (git-ignored; Optlab's read-only lake access). Prints the counts.

  wt.sh snapshot INTEGRATION_WT OUTDIR
      Record the integration tree's state as the base for `changed` and `integrate`: its HEAD, a manifest of
      changed/deleted paths, copies of the changed files (OUTDIR/files/). Take it right before seeding a wave.

  wt.sh changed BASE_SNAPSHOT WT...
      Per worktree, the paths whose content differs from the seed; then every path changed in more than one
      worktree (an ownership overlap). Read-only: run it while the agents work.

  wt.sh integrate AGENT_WT INTEGRATION_WT BASE_SNAPSHOT [--dry-run]
      Bring one agent's changes (relative to its seed) into the integration tree, file by file:
        integration copy still equals the seed   -> take the agent's file (or its deletion)
        integration copy already equals agent's  -> nothing
        both changed                             -> 3-way merge (git merge-file integration seed agent): clean
                                                    -> written; conflict -> integration file untouched, all
                                                    versions saved under BASE_SNAPSHOT/conflicts-<agent>/
      Creates no .orig/.rej files and skips any the agent left. Exit 1 when something conflicted.

  wt.sh remove NAME
      git worktree remove --force .claude/worktrees/NAME (discards its uncommitted changes: integrate first).
      Refuses locked worktrees and anything that is not a registered worktree under .claude/worktrees.
EOF
}

die() { echo "wt.sh: $*" >&2; exit 1; }

TOP=$(git rev-parse --show-toplevel 2>/dev/null) || die "run inside the repo (or one of its worktrees)"
MAIN=$(dirname "$(git -C "$TOP" rev-parse --path-format=absolute --git-common-dir)")
WTROOT="$MAIN/.claude/worktrees"
TMP=$(mktemp -d "${TMPDIR:-/tmp}/wt.XXXXXX")
trap 'rm -rf -- "${TMP:?}"' EXIT

absdir() { [[ -d $1 ]] || die "not a directory: $1"; (cd "$1" && pwd -P); }
valid_name() { [[ $1 =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || die "bad worktree name: $1"; }
worktree_top() {  # the dir must be a worktree root of this repo
  local d
  d=$(absdir "$1")
  [[ $(git -C "$d" rev-parse --show-toplevel 2>/dev/null) == "$d" ]] || die "not a git worktree root: $d"
  [[ $(dirname "$(git -C "$d" rev-parse --path-format=absolute --git-common-dir)") == "$MAIN" ]] || die "$d is not a worktree of $MAIN"
  echo "$d"
}

# Changes of a tree relative to its HEAD: "M<TAB>path" (exists: copy it) or "D<TAB>path" (gone).
changes() {
  local tree=$1 e p
  while IFS= read -r -d '' e; do
    p=${e:3}
    case $p in *.orig | *.rej) echo "wt.sh: skipping leftover $tree/$p" >&2; continue ;; esac
    if [[ -e $tree/$p || -L $tree/$p ]]; then printf 'M\t%s\n' "$p"; else printf 'D\t%s\n' "$p"; fi
  done < <(git -C "$tree" status --porcelain=v1 -z --untracked-files=all --no-renames)
}

copy_listed() {  # SRC DST, paths on stdin (one per line)
  tr '\n' '\0' | tar -C "$1" --null -T - -cf - | tar -C "$2" -xf -
}

# ---------------------------------------------------------------- snapshot state
declare -A MAN=()
SNAP='' SNAPHEAD=''
load_snapshot() {
  SNAP=$(absdir "$1")
  [[ -f $SNAP/.wt-head && -f $SNAP/.wt-manifest ]] || die "$SNAP is not a wt.sh snapshot"
  SNAPHEAD=$(<"$SNAP/.wt-head")
  local s p
  while IFS=$'\t' read -r s p; do [[ -z $p ]] || MAN[$p]=$s; done <"$SNAP/.wt-manifest"
}

seed_version() {  # path dest: write the seed's version of path to dest; return 1 when the seed had no such file
  local p=$1 dst=$2
  case ${MAN[$p]:-} in
    D) return 1 ;;
    M) cp -- "$SNAP/files/$p" "$dst"; return 0 ;;
  esac
  git -C "$MAIN" cat-file -e "$SNAPHEAD:$p" 2>/dev/null || return 1
  git -C "$MAIN" cat-file --filters "$SNAPHEAD:$p" >"$dst"  # working-tree form (LFS smudged)
}

same() {  # A B: both absent ("") or byte-identical
  [[ -z $1 && -z $2 ]] && return 0
  [[ -n $1 && -n $2 ]] && cmp -s -- "$1" "$2"
}

agent_changed() {  # AGENT_WT -> paths whose content differs from the seed
  local wt=$1 s p a b
  local -A cand=()
  while IFS=$'\t' read -r s p; do [[ -z $p ]] || cand[$p]=1; done < <(changes "$wt")
  for p in "${!MAN[@]}"; do cand[$p]=1; done
  ((${#cand[@]})) || return 0
  while IFS= read -r p; do
    a=''; [[ -f $wt/$p || -L $wt/$p ]] && a=$wt/$p
    b=''; seed_version "$p" "$TMP/seed" && b=$TMP/seed
    same "$a" "$b" || echo "$p"
  done < <(printf '%s\n' "${!cand[@]}" | sort)
}

# ---------------------------------------------------------------- commands
cmd_seed() {
  local name='' from='' btenv=0
  while (($#)); do
    case $1 in
      --from) from=$2; shift 2 ;;
      --backtest-env) btenv=1; shift ;;
      -*) die "seed: unknown option $1" ;;
      *) [[ -z $name ]] || die "seed: one NAME"; name=$1; shift ;;
    esac
  done
  [[ -n $name ]] || die "usage: seed NAME [--from INTEGRATION_WT]"
  valid_name "$name"
  local dest="$WTROOT/$name" src='' at nm=0 nd=0 list
  [[ ! -e $dest ]] || die "$dest already exists"
  if [[ -n $from ]]; then src=$(worktree_top "$from"); at=$(git -C "$src" rev-parse HEAD)
  else at=$(git -C "$MAIN" rev-parse HEAD); fi
  mkdir -p "$WTROOT"
  git -C "$MAIN" worktree add --quiet --detach "$dest" "$at"
  if [[ -n $src ]]; then
    list=$(changes "$src")
    nm=$(grep -c $'^M\t' <<<"$list" || true)
    nd=$(grep -c $'^D\t' <<<"$list" || true)
    ((nm == 0)) || grep $'^M\t' <<<"$list" | cut -f2- | copy_listed "$src" "$dest"
    local p
    while IFS= read -r p; do rm -f -- "$dest/${p:?}"; done < <(grep $'^D\t' <<<"$list" | cut -f2- || true)
  fi
  if ((btenv)) && [[ -e $MAIN/backtest/.env ]]; then ln -sfn "$MAIN/backtest/.env" "$dest/backtest/.env"; fi
  echo "seeded $dest at $(git -C "$dest" rev-parse --short HEAD)${src:+: $nm files copied, $nd deleted from $src}"
  [[ ! -e $MAIN/.env ]] || echo "reminder: load_dotenv walks up to $MAIN/.env: a writable Lake() started in here attaches PROD"
}

cmd_snapshot() {
  (($# == 2)) || die "usage: snapshot INTEGRATION_WT OUTDIR"
  local src out list nm nd
  src=$(worktree_top "$1")
  out=$2
  if [[ -e $out && -n $(ls -A "$out") ]]; then die "$out exists and is not empty"; fi
  mkdir -p "$out/files"
  out=$(absdir "$out")
  case "$out/" in "$src"/*) die "OUTDIR must be outside the integration tree" ;; esac
  list=$(changes "$src")
  git -C "$src" rev-parse HEAD >"$out/.wt-head"
  echo "$src" >"$out/.wt-src"
  printf '%s\n' "$list" | sed '/^$/d' >"$out/.wt-manifest"
  nm=$(grep -c $'^M\t' <<<"$list" || true)
  nd=$(grep -c $'^D\t' <<<"$list" || true)
  ((nm == 0)) || grep $'^M\t' <<<"$list" | cut -f2- | copy_listed "$src" "$out/files"
  echo "snapshot of $src at $(git -C "$src" rev-parse --short HEAD): $nm changed files, $nd deletions -> $out"
}

cmd_changed() {
  (($# >= 2)) || die "usage: changed BASE_SNAPSHOT WT..."
  load_snapshot "$1"
  shift
  local wt p name
  local -A seen=() multi=()
  for wt in "$@"; do
    wt=$(worktree_top "$wt")
    name=$(basename "$wt")
    [[ $(git -C "$wt" rev-parse HEAD) == "$SNAPHEAD" ]] || echo "warning: $name HEAD differs from the snapshot's" >&2
    local -a ps=()
    mapfile -t ps < <(agent_changed "$wt")
    echo "$name: ${#ps[@]} changed"
    for p in "${ps[@]}"; do
      echo "  $p"
      if [[ -n ${seen[$p]:-} ]]; then multi[$p]="${seen[$p]} $name"; seen[$p]=${multi[$p]}; else seen[$p]=$name; fi
    done
  done
  if ((${#multi[@]})); then
    echo "OVERLAP (changed in more than one worktree):"
    for p in "${!multi[@]}"; do echo "  $p: ${multi[$p]}"; done | sort
  else
    echo "no overlaps"
  fi
}

cmd_integrate() {
  local dry=0
  local -a pos=()
  while (($#)); do
    case $1 in
      --dry-run) dry=1; shift ;;
      -*) die "integrate: unknown option $1" ;;
      *) pos+=("$1"); shift ;;
    esac
  done
  ((${#pos[@]} == 3)) || die "usage: integrate AGENT_WT INTEGRATION_WT BASE_SNAPSHOT [--dry-run]"
  local agent int name
  agent=$(worktree_top "${pos[0]}")
  int=$(worktree_top "${pos[1]}")
  [[ $agent != "$int" ]] || die "agent and integration tree are the same"
  load_snapshot "${pos[2]}"
  name=$(basename "$agent")
  [[ $(git -C "$agent" rev-parse HEAD) == "$SNAPHEAD" ]] || echo "warning: $name HEAD differs from the snapshot's; seed versions come from the snapshot" >&2
  local conf="$SNAP/conflicts-$name" p a b i rc
  local n_copy=0 n_del=0 n_merge=0 n_same=0 n_conf=0
  local -a ps=()
  mapfile -t ps < <(agent_changed "$agent")
  for p in "${ps[@]}"; do
    a=''; [[ -f $agent/$p || -L $agent/$p ]] && a=$agent/$p
    b=''; seed_version "$p" "$TMP/seed" && b=$TMP/seed
    i=''; [[ -f $int/$p || -L $int/$p ]] && i=$int/$p
    if same "$i" "$a"; then
      n_same=$((n_same + 1)); echo "  same      $p"
    elif same "$i" "$b"; then  # integration untouched since the seed: take the agent's version
      if [[ -n $a ]]; then
        ((dry)) || { mkdir -p -- "$(dirname "$int/$p")"; cp --preserve=mode -- "$a" "$int/$p"; }
        n_copy=$((n_copy + 1)); echo "  copied    $p"
      else
        ((dry)) || rm -f -- "$int/${p:?}"
        n_del=$((n_del + 1)); echo "  deleted   $p"
      fi
    else  # both sides changed it
      rc=1
      if [[ -n $a && -n $i ]]; then
        [[ -n $b ]] || : >"$TMP/seed"
        set +e
        git merge-file -p -L integration -L seed -L "$name" -- "$i" "$TMP/seed" "$a" >"$TMP/merged" 2>/dev/null
        rc=$?
        set -e
      fi
      if ((rc == 0)); then
        ((dry)) || cat -- "$TMP/merged" >"$i"
        n_merge=$((n_merge + 1)); echo "  merged    $p"
      else
        n_conf=$((n_conf + 1))
        local why='overlapping edits'
        if [[ -z $a ]]; then why='agent deleted it, integration changed it'
        elif [[ -z $i ]]; then why='integration deleted it, agent changed it'
        elif ((rc < 0 || rc > 127)); then why='merge failed (binary?)'; fi
        echo "  CONFLICT  $p ($why)"
        if ((!dry)); then
          mkdir -p -- "$(dirname "$conf/$p")"
          [[ -z $b ]] || cp -- "$b" "$conf/$p.seed"
          [[ -z $a ]] || cp -- "$a" "$conf/$p.agent"
          [[ -z $i ]] || cp -- "$i" "$conf/$p.integration"
          [[ ! -s $TMP/merged ]] || cp -- "$TMP/merged" "$conf/$p.merged"
        fi
      fi
      : >"$TMP/merged"
    fi
  done
  echo "$name -> $(basename "$int"): ${#ps[@]} changed by the agent; $n_copy copied, $n_del deleted, $n_merge merged, $n_same already there, $n_conf conflicts$( ((dry)) && echo ' (dry run: nothing written)')"
  local left
  left=$(find "$int" \( -name .git -o -name node_modules -o -name .venv \) -prune -o \( -name '*.orig' -o -name '*.rej' \) -print)
  [[ -z $left ]] || { echo "leftover patch files in the integration tree (delete them):"; echo "$left" | sed 's/^/  /'; }
  if ((n_conf)); then
    ((dry)) || echo "conflict versions saved under $conf/"
    return 1
  fi
}

cmd_remove() {
  (($# == 1)) || die "usage: remove NAME"
  local name=$1 dest n
  valid_name "$name"
  dest="$WTROOT/${name:?}"
  local block
  block=$(git -C "$MAIN" worktree list --porcelain | awk -v d="worktree $dest" '$0 == d {on=1} on && $0 == "" {exit} on {print}')
  [[ -n $block ]] || die "not a registered worktree: $dest"
  ! grep -q '^locked' <<<"$block" || die "$dest is locked (another agent may still use it); unlock it first if it is really done"
  n=$(git -C "$dest" status --porcelain --untracked-files=all | wc -l)
  git -C "$MAIN" worktree remove --force "${dest:?}"
  echo "removed $dest ($n uncommitted paths discarded)"
}

case ${1:-} in
  seed) shift; cmd_seed "$@" ;;
  snapshot) shift; cmd_snapshot "$@" ;;
  changed) shift; cmd_changed "$@" ;;
  integrate) shift; cmd_integrate "$@" ;;
  remove) shift; cmd_remove "$@" ;;
  -h | --help | help | '') usage ;;
  *) usage >&2; exit 2 ;;
esac
