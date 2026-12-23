#!/usr/bin/env python3
"""Checks which of Dolphin's own files Project Rio changes.

Every Dolphin file we edit can conflict when we merge the next Dolphin release, so each one is
listed in Tools/dolphin-files.txt with the reason. This compares the current commit with the Dolphin
release in Tools/dolphin-base.txt and fails when:
  - a Dolphin file is changed, renamed or deleted but isn't listed
  - a listed file no longer differs from Dolphin, so its line should go
Files Rio adds are ours and don't need listing. A path ending in /* covers a whole folder.

Usage: check-dolphin-files.py [--ref HEAD]
The Dolphin commit has to be in the repository. See docs/merging_dolphin.md.
"""

import argparse
import pathlib
import subprocess
import sys

TOOLS = pathlib.Path(__file__).resolve().parent
BASE_FILE = TOOLS / "dolphin-base.txt"
LIST_FILE = TOOLS / "dolphin-files.txt"


def read_base():
    tag, commit = BASE_FILE.read_text(encoding="utf-8").split()
    return tag, commit


def read_list(text):
    """Returns ({path: reason}, [problems]) from lines of `path: reason`."""
    listed, problems = {}, []
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        path, separator, reason = line.partition(": ")
        if not separator or not reason.strip():
            problems.append(f"{LIST_FILE.name}:{number}: needs a reason, as `path: reason`")
        elif path in listed:
            problems.append(f"{LIST_FILE.name}:{number}: {path} is listed twice")
        listed[path] = reason.strip()
    return listed, problems


def changed_dolphin_files(commit, ref):
    """Returns {path: status} for the files of `commit` that `ref` changes (M), deletes (D) or
    changes the type of (T). A rename counts as deleting the old path."""
    output = subprocess.run(
        ["git", "diff", "--no-renames", "--diff-filter=MDT", "--name-status", "-z", commit, ref],
        check=True, capture_output=True, cwd=TOOLS.parent).stdout.decode("utf-8")
    fields = output.split("\0")[:-1]
    return dict(zip(fields[1::2], fields[0::2]))


def covers(entry, path):
    return path.startswith(entry[:-1]) if entry.endswith("/*") else path == entry


def find_problems(listed, changed):
    problems = [f"{path} is Dolphin's file and {'is deleted' if status == 'D' else 'is changed'} "
                f"here. Move the change into a Rio file if you can, or list it with the reason"
                for path, status in sorted(changed.items())
                if not any(covers(entry, path) for entry in listed)]
    problems += [f"{entry} is listed but matches Dolphin. Remove its line"
                 for entry in sorted(listed) if not any(covers(entry, path) for path in changed)]
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ref", default="HEAD", help="commit to check (default: HEAD)")
    args = parser.parse_args()

    tag, commit = read_base()
    listed, problems = read_list(LIST_FILE.read_text(encoding="utf-8"))
    changed = changed_dolphin_files(commit, args.ref)
    problems += find_problems(listed, changed)
    for problem in problems:
        print(problem)
    if problems:
        print(f"\n{len(problems)} problem(s). See docs/merging_dolphin.md.")
        return 1
    print(f"{len(changed)} of Dolphin {tag}'s files are changed, all listed in {LIST_FILE.name}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
