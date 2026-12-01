"""Write a .env file with random values for every generated setting in .env.example
(US-20). Optional settings, such as a provider's API key, are left empty to fill in.

Run from the repository root:  py tools/dev/make_env.py
It refuses to replace an existing .env unless you pass --force. When .env.example
gains settings, add just those to your .env, keeping every value it already has,
with:  py tools/dev/make_env.py --update
"""

import argparse
import re
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SETTING = re.compile(r"^([A-Z][A-Z0-9_]*)=")
PLACEHOLDER = "replace-me"
"""The value of every generated setting. An optional setting is left as it is."""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--force", action="store_true", help="replace an existing .env")
    choice.add_argument(
        "--update",
        action="store_true",
        help="add the settings an existing .env lacks, keeping every value it has",
    )
    parser.add_argument(
        "--output", type=Path, default=ROOT / ".env", help="default: .env"
    )
    args = parser.parse_args(argv)
    example = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()

    if args.update:
        return _update(args.output, example)
    if args.output.exists() and not args.force:
        print(
            f"{args.output} already exists. Pass --force to replace it, or --update "
            "to add only the settings it lacks.",
            file=sys.stderr,
        )
        return 1
    lines = [_filled(line) for line in example]
    args.output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {args.output} with new random values. Keep it out of git.")
    return 0


def _update(output: Path, example: list[str]) -> int:
    if not output.exists():
        print(
            f"{output} does not exist yet. Run without --update to create it.",
            file=sys.stderr,
        )
        return 1
    current = output.read_text(encoding="utf-8")
    present = {
        match.group(1)
        for line in current.splitlines()
        if (match := SETTING.match(line))
    }
    added: list[str] = []
    block: list[str] = []
    comments: list[str] = []
    for line in example:
        match = SETTING.match(line)
        if match is None:
            comments = [] if not line.strip() else [*comments, line]
            continue
        if match.group(1) not in present:
            block.extend([*comments, _filled(line)])
            added.append(match.group(1))
        comments = []
    if not added:
        print(f"{output} already has every setting in .env.example.")
        return 0
    text = current if current.endswith("\n") or not current else current + "\n"
    output.write_text(text + "\n".join(["", *block]) + "\n", encoding="utf-8")
    print(f"Added {len(added)} setting(s) to {output}: {', '.join(added)}")
    return 0


def _filled(line: str) -> str:
    """The example line, with a new random value if it holds the placeholder."""
    match = SETTING.match(line)
    if match and line == f"{match.group(1)}={PLACEHOLDER}":
        return f"{match.group(1)}={secrets.token_urlsafe(32)}"
    return line


if __name__ == "__main__":
    sys.exit(main())
