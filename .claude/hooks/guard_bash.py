#!/usr/bin/env python3
"""PreToolUse guard for Bash in the stock-lake checkout (see CLAUDE.md "Git and multi-session work").

Blocks (exit 2, reason on stderr):
  - git add -A / --all / .          stage explicit paths only (shared checkout)
  - docker compose config            without -q: it prints deploy/.env secrets interpolated
  - git switch, git checkout <ref>  this checkout is what prod syncs from; path restores with `--` are allowed
  - printing a .env file            cat/head/tail/less/more/bat/grep/sed/awk/strings/... on a path named .env
                                    (any dir: deploy/.env too) or under .secrets/ (provision_domain.sh output)
Anything it can't parse is allowed (never break normal work)."""
import json
import os
import re
import shlex
import sys

PRINTERS = {'cat', 'head', 'tail', 'less', 'more', 'bat', 'batcat', 'grep', 'egrep', 'rg', 'sed', 'awk', 'strings',
            'xxd', 'od', 'nl', 'tac', 'cut', 'sort', 'uniq', 'diff', 'jq', 'base64', 'hexdump', 'view', 'vi', 'vim'}
SPLIT = re.compile(r'&&|\|\||;|\||\n')
WHY = 'Blocked by .claude/hooks/guard_bash.py (CLAUDE.md "Git and multi-session work"): '


def tokens(seg):
    try:
        t = shlex.split(seg, posix=True)
    except ValueError:
        t = seg.split()
    while t and (re.match(r'^[A-Za-z_][A-Za-z0-9_]*=', t[0]) or t[0] in ('sudo', 'command', 'exec', 'env', 'time')):
        t = t[1:]
    return t


def git_sub(t):
    """(subcommand, args) for a git invocation, skipping -C <dir> / -c k=v / --git-dir=... options."""
    i = 1
    while i < len(t) and t[i].startswith('-'):
        i += 2 if t[i] in ('-C', '-c') else 1
    return (t[i], t[i + 1:]) if i < len(t) else (None, [])


def is_env(arg):
    """A .env file (the root one, deploy/.env, backtest/.env) or a provision_domain.sh secrets file
    (deploy/.secrets/<name>.env)."""
    a = arg.rstrip('/')
    return os.path.basename(a) in ('.env', 'notebooks.env') or a == '.secrets' or a.startswith('.secrets/') or '/.secrets' in a


def check(cmd):
    for seg in SPLIT.split(cmd):
        t = tokens(seg.strip())
        if not t:
            continue
        prog = os.path.basename(t[0])
        if prog == 'git':
            sub, args = git_sub(t)
            if sub == 'add' and any(a in ('-A', '--all', '.') for a in args):
                return WHY + '`git add -A/--all/.` stages other sessions\' files. Stage explicit paths only.'
            if sub == 'switch':
                return WHY + 'don\'t switch branches in this checkout (it is what prod syncs from). Build branch ' \
                             'commits from a temporary index (GIT_INDEX_FILE + commit-tree) and push them.'
            if sub == 'checkout' and '--' not in args:
                return WHY + '`git checkout` without `--` switches branches or discards shared edits. To restore a ' \
                             'file use `git checkout HEAD -- <path>`; for branches use a temporary index.'
        elif prog in ('docker', 'docker-compose') and 'config' in t and (prog == 'docker-compose' or 'compose' in t) \
                and not any(a in ('-q', '--quiet', '--services', '--volumes', '--images', '--networks', '--profiles')
                            for a in t):
            return WHY + '`docker compose config` prints deploy/.env values interpolated. Use `config -q` to ' \
                         'validate, or `config --services`.'
        elif prog in PRINTERS and any(is_env(a) for a in t[1:] if not a.startswith('-') or a.startswith('<')):
            return WHY + 'never print .env values. Load them in code (load_dotenv) or compare without printing.'
        elif any(a in ('<', '<<<') for a in t) and any(is_env(a) for a in t):
            return WHY + 'never print .env values.'
    return None


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    if data.get('tool_name') != 'Bash':
        return 0
    reason = check(str((data.get('tool_input') or {}).get('command') or ''))
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
