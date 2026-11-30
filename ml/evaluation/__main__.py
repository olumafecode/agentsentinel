"""Run or check the evaluation notebooks (US-04.5). From the repository root:

    py -m ml.evaluation run     run each notebook and save it with its outputs
    py -m ml.evaluation check   run each notebook and compare with the committed one

Run ``run`` after anything that changes what a notebook shows, such as a new model
version, and commit the notebook it writes.
"""

import argparse
import sys
from collections.abc import Sequence

from nbclient.exceptions import CellExecutionError

from ml.evaluation.notebooks import NOTEBOOKS, differences, execute, read, write


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ml.evaluation")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="run each notebook and save it with its outputs")
    commands.add_parser("check", help="run each notebook and compare its outputs")
    args = parser.parse_args(argv)

    failed = False
    for path in NOTEBOOKS:
        try:
            fresh = execute(path)
        except CellExecutionError as exc:
            print(f"{path.name} stopped with an error:\n{exc}", file=sys.stderr)
            failed = True
            continue
        if args.command == "run":
            write(fresh, path)
            print(f"Wrote {path.name} with its outputs.")
            continue
        found = differences(read(path), fresh)
        if found:
            print(f"{path.name} no longer shows what it computes:", file=sys.stderr)
            for line in found:
                print(f"  {line}", file=sys.stderr)
            print("Run 'py -m ml.evaluation run' and commit it.", file=sys.stderr)
            failed = True
        else:
            print(f"{path.name} matches what it computes now.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
