"""Regenerate the guardrail goldens (release hashes and, where dagster is importable, the Dagster names snapshot).

    python -m tests.guardrails.update              # show what would change, write nothing
    python -m tests.guardrails.update --i-mean-it  # write the goldens

Run from the repo root. Only for an intended change to views/docs or to live Dagster names: a refactor must pass
the guardrail tests unchanged instead.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HASHES = ROOT / 'tests' / 'guardrails' / 'release_hashes.json'
NAMES = ROOT / 'tests' / 'orchestration' / 'snapshots' / 'dagster_names.json'


def _dump(obj):
    return json.dumps(obj, indent=2, sort_keys=True) + '\n'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--i-mean-it', action='store_true', help='actually overwrite the golden files')
    args = ap.parse_args(argv)
    sys.path.insert(0, str(ROOT))
    from tests.guardrails.test_release_hash import domains
    targets = {HASHES: _dump({n: d.release_hash() for n, d in sorted(domains().items())})}
    try:
        import dagster  # noqa: F401
    except ImportError:
        print('dagster not importable: skipping the Dagster names snapshot (use the scratch/image venv)')
    else:
        from tests.orchestration.test_dagster_names_snapshot import snapshot
        targets[NAMES] = _dump(snapshot())
    for path, text in targets.items():
        old = path.read_text() if path.exists() else None
        state = 'unchanged' if old == text else ('new' if old is None else 'CHANGED')
        print(f'{path.relative_to(ROOT)}: {state}')
        if state != 'unchanged' and args.i_mean_it:
            path.write_text(text)
    if not args.i_mean_it:
        print('dry run: pass --i-mean-it to write')
    return 0


if __name__ == '__main__':
    sys.exit(main())
