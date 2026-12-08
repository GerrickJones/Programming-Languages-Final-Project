"""Milestone 1 grammar checker.

Usage:
    python -m sapl.check_grammar                      # check every file in examples/
    python -m sapl.check_grammar FILE [FILE ...]      # check specific files
    python -m sapl.check_grammar FILE --tree          # also print the parse tree
    python -m sapl.check_grammar --expect-fail DIR    # files in DIR must FAIL to parse
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .grammar import SaplSyntaxError, get_parser, parse_file

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DIR = ROOT / "examples"


def _collect(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for p in map(Path, paths):
        files.extend(sorted(p.glob("*.sapl")) if p.is_dir() else [p])
    return files


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check SAPL programs against the grammar.")
    ap.add_argument("paths", nargs="*", help="files or directories (default: examples/)")
    ap.add_argument("--tree", action="store_true", help="print the parse tree for each file")
    ap.add_argument("--expect-fail", action="store_true",
                    help="succeed only if every file has a syntax error")
    args = ap.parse_args(argv)

    get_parser()  # fail fast if the grammar itself has an LALR conflict
    files = _collect(args.paths or [str(DEFAULT_DIR)])
    if not files:
        print("No .sapl files found.")
        return 1

    ok = 0
    for f in files:
        try:
            tree = parse_file(f)
        except SaplSyntaxError as e:
            if args.expect_fail:
                ok += 1
                print(f"  REJECTED (as expected)  {f.name}")
                print(f"      {e.diagnostic}".replace("\n", "\n      "))
            else:
                print(f"  SYNTAX ERROR  {f.name}")
                print(f"      {e.diagnostic}".replace("\n", "\n      "))
                print("      " + e.context.replace("\n", "\n      "))
            continue
        if args.expect_fail:
            print(f"  UNEXPECTEDLY PARSED  {f.name}")
        else:
            ok += 1
            print(f"  PARSED  {f.name}")
            if args.tree:
                print(tree.pretty())

    print(f"\n{ok}/{len(files)} files behaved as expected.")
    return 0 if ok == len(files) else 1


if __name__ == "__main__":
    sys.exit(main())
