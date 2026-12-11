# 0012 · 🤖 Built by parallel Claude sessions under written rules

**Status:** accepted · **Date:** 2026-11-09 onward (#15, #16, #34, #72)

## Context

Most of the code was written by Claude Code sessions, often several at once, in one shared checkout that also runs
the live workers and dashboards. Sessions can step on each other's files, commit each other's work, or touch prod
from a worktree.

## Decision

- **CLAUDE.md is the rulebook:** imperative rules, the traps that bit before, and a doc map with one home per topic.
- **Project skills** (`.claude/skills/`) encode the workflows: query, ops, change, ship, parallel build, verify,
  research.
- **A Bash guard hook** blocks `git add -A`, branch switches, and printing secrets or unmasked compose config.
- **No branch switching in the shared tree:** a branch commit is built from a temporary git index and pushed, and only
  explicit paths are staged.
- **Worktrees are read-only against prod:** only `Lake(read_only=True)` and pytest run there.
- Big changes are planned up front, then built by parallel subagents under a file-ownership map, and verified once on
  the merged tree.
- Merging needs the owner's OK (a standing OK for one's own tested work since 2026-12-02); releases happen in quiet
  windows between scheduled jobs.

## Consequences

- 👍 118 merged PRs in 30 days (2026-11-07 → 2026-12-06), each with a written test plan and a verification section.
- 👍 Mistakes turn into rules: each trap in CLAUDE.md is a short note about something that already went wrong once.
- 👎 The rules have to be maintained; stale rules cost tokens and mislead.
