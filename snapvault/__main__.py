import argparse
from pathlib import Path

import yaml

from snapvault.capture import create_capture
from snapvault.processor import describe, log_text, process
from snapvault.publish import publish
from snapvault.update import update


def report_errors(command, *args):
    """Run command and print a configuration error as one line instead of a traceback."""
    try:
        return int(bool(command(*args)))
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        print(f"Could not process captures: {log_text(' '.join(describe(exc).split()))}")
        return 1


def main():
    parser = argparse.ArgumentParser(prog="snapvault")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("process")
    command.add_argument("--repo-root", type=Path, default=Path("."))
    command.add_argument("--dry-run", action="store_true")
    publishing = commands.add_parser("publish")
    publishing.add_argument("branch")
    creating = commands.add_parser("new", help="create a READY capture in the inbox")
    source = creating.add_mutually_exclusive_group(required=True)
    source.add_argument("--url")
    source.add_argument("--text")
    creating.add_argument("--title", help="stored as the capture's note")
    creating.add_argument("--repo-root", type=Path, default=Path("."))
    updating = commands.add_parser("update", help="move this repository to a snapvault release")
    updating.add_argument("--to", metavar="VERSION", help="release to use; the latest by default")
    updating.add_argument("--apply", action="store_true", help="write and commit the changes")
    updating.add_argument("--overwrite", action="store_true",
                          help="also replace processor files that you edited")
    updating.add_argument("--repo-root", type=Path, default=Path("."))
    args = parser.parse_args()
    if args.command == "publish":
        return report_errors(publish, args.branch)
    if args.command == "update":
        try:
            return update(args.repo_root, args.to, args.apply, args.overwrite)
        except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
            print(f"Could not update: {log_text(' '.join(describe(exc).split()))}")
            return 1
    if args.command == "new":
        try:
            folder = create_capture(args.repo_root, args.url, args.text, args.title)
        except (OSError, ValueError) as exc:
            print(f"Could not create capture: {exc}")
            return 1
        print(folder)
        return 0
    return report_errors(process, args.repo_root, args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
