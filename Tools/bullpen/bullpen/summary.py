"""One short summary of every check run on a build, to paste into a pull request.

    python -m bullpen.boot_check --binary <build> > boot.log 2>&1; echo "exit $?" >> boot.log
    python -m bullpen.summary --binary <build> --check "Fast Reset=boot.log" \\
        --compare bullpen-compare --target upstream/<release branch> \\
        --why "games/mercy=the home run now has its Dead Ball Reason" \\
        --not-tested "the desktop app" [--out summary.md]

It says how many checks passed and failed, what they ran on, which tests the work changed, and what
wasn't tested. The versions are read from the build itself, not from what anyone says it is. Run it with the same Python environment as the
checks, since it reports that environment's pyrio.

--target is the branch the pull request goes into. Every test added, changed or removed since the work
left it is listed, uncommitted ones too, because a pass means less if the test was changed to get it.
--why gives the reason for one, by the name in that list. A changed or removed test without a reason is
marked.

--check takes the saved output of any of Bullpen's checks, of bullpen.test or of pytest. The "exit" line
at its end is how a finished run is told from one that stopped partway, which isn't counted as a pass.
--compare takes a compare run's --out folder, whose own report (report.py) has the details.

It exits 1 unless everything passed.
"""

from __future__ import annotations

import argparse
import json
import platform
import re
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path

from .report import _git, _md_cell, build_info, bullpen_info

GOOD, BAD = ("PASS", "SAME", "ok"), ("FAIL", "DIFF")
# What decides whether a run passes, from the repository's top
BULLPEN = "Tools/bullpen/"
TESTS = tuple(BULLPEN + p for p in (
    "tests", "games", "changes", "codes", "inventory.json", "bullpen/*_check.py", "bullpen/answer_key.py",
    "bullpen/capture.py", "bullpen/changes.py", "bullpen/compare.py", "bullpen/games.py", "bullpen/jsondiff.py",
    "bullpen/digests.py", "bullpen/quick_match.py", "bullpen/replay.py", "bullpen/saved.py", "bullpen/test.py")) + ("Source/UnitTests",)
SHOWN = 20      # failures named for each check, and added tests named


@dataclass
class Check:
    name: str
    result: str = "Passed"      # or Failed, Not finished, No results
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    notes: str = ""
    failures: list[str] = field(default_factory=list)


def read_check(name: str, text: str) -> Check:
    c = Check(name)
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    ended = re.fullmatch(r"exit (\d+)", lines[-1]) if lines else None
    for line in lines:
        word, _, rest = line.partition(" ")
        if re.fullmatch(r"PASS in \d+ s.*", line):    # bullpen.test's last line, not a test
            continue
        if word in GOOD and rest:
            c.passed += 1
        elif word in BAD and rest:
            c.failed += 1
            c.failures.append(rest.strip())
        elif word.lower() == "skip" and rest:
            c.skipped += 1
            c.notes += ("; " if c.notes else "skipped: ") + re.split(r"\s{2,}", rest.strip())[0]
        elif word == "FAILED":          # pytest's
            c.failures.append(rest.strip())
        elif re.search(r"\b\d+ (passed|failed|errors?)\b.* in [\d.]+s", line):
            for count, what in re.findall(r"(\d+) (passed|failed|errors?|skipped)\b", line):
                kind = what if what in ("passed", "skipped") else "failed"
                setattr(c, kind, getattr(c, kind) + int(count))
    if ended is None:
        c.result = "Not finished"
    elif c.failed or int(ended[1]):
        c.result = "Failed"
    elif not c.passed:
        c.result = "No results"
    return c


def read_compare(folder: Path, build: dict) -> tuple[Check, dict, str]:
    """A compare run as a check, the build it compared with, and that build's label."""
    d = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    t, where = d["totals"], d["provenance"]
    base = where["base"]
    c = Check(f"Stat files compared with {base}", passed=t["match"] + t["intended"],
              failed=t["unexpected"] + t["failed"], notes=d["verdict"]["level"])
    if d["verdict"]["partial"]:
        c.notes += f"; a {d['verdict']['partial']}"
    if not d["verdict"]["ok"]:
        c.result = "Failed"
    if build.get("sha256") not in [where["builds"][label].get("sha256") for label in where["compared"]]:
        c.result, c.notes = "Failed", "this compare was run on another build"
    return c, where["builds"][base], base


@dataclass
class Changed:
    name: str
    how: str            # added, changed or removed
    detail: str = ""    # for a kept game, which parts of game.json


def _game_parts(before: str | None, path: str) -> str:
    try:
        old = json.loads(before or "")
        new = json.loads((Path(_git("rev-parse", "--show-toplevel") or ".") / path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return ", ".join(f"`{k}`" for k in sorted(old.keys() | new.keys()) if old.get(k) != new.get(k))


def changed_tests(target: str) -> list[Changed] | None:
    """The tests that differ from where this work left the target branch. None if git can't say."""
    start = _git("merge-base", target, "HEAD")
    where = [f":(top,glob){t}" if "*" in t else f":(top){t}" for t in TESTS]
    diff = start and _git("diff", "--name-status", "--no-renames", start, "--", *where)
    new = _git("ls-files", "--others", "--exclude-standard", "--full-name", "--", *where)
    if diff is None or new is None or not start:
        return None
    files = [line.split("\t", 1) for line in diff.splitlines()] + [["A", path] for path in new.splitlines()]
    found: dict[str, tuple[set[str], list[str]]] = {}
    for status, path in files:
        name = path.removeprefix(BULLPEN)
        if name.startswith("games/"):       # a game is one test, whatever files it's made of
            name = "/".join(name.split("/")[:2])
        kinds, parts = found.setdefault(name, (set(), []))
        kinds.add(status[0])
        if name.startswith("games/") and status[0] == "M":
            parts.append(_game_parts(_git("show", f"{start}:{path}"), path) if path.endswith("game.json")
                         else f"`{path.rsplit('/', 1)[1]}`")
    return [Changed(name, {"A": "added", "D": "removed"}.get("".join(kinds), "changed"),
                    ", ".join(p for p in parts if p))
            for name, (kinds, parts) in sorted(found.items())]


def _changed_lines(tests: list[Changed] | None, target: str | None, why: dict[str, str]) -> list[str]:
    if target is None:
        return ["Not stated."]
    if tests is None:
        return [f"**Couldn't compare the tests with {target}.**"]
    if not tests:
        return [f"None, compared with {target}."]
    added = [t for t in tests if t.how == "added"]
    many = len(added) > SHOWN       # then they're counted by folder. Changed and removed ones are always listed
    rows = [[t.name, t.how, t.detail, why.get(t.name, "" if t.how == "added" else "**No reason given**")]
            for t in sorted(tests, key=lambda t: (t.how == "added", t.name))
            if t.how != "added" or not many]
    out = [f"Compared with {target}:"]
    if rows:
        out += ["", *_table(["Test", "", "What", "Why"], rows)]
    if many:
        folders = Counter(t.name.rpartition("/")[0] or "Tools/bullpen" for t in added)
        out += ["", f"Added {len(added)}: " + ", ".join(f"{n} in {folder}" for folder, n in sorted(folders.items())) + "."]
    return out


def pyrio_version() -> str:
    """The pyrio in use. One run from source, by PYTHONPATH, isn't the version that's installed."""
    try:
        import pyrio
    except ImportError:
        return "none"
    used = Path(pyrio.__file__).resolve()
    try:
        dist = metadata.distribution("projectrio")
        if Path(str(dist.locate_file("pyrio/__init__.py"))).resolve() == used:
            return dist.version
    except metadata.PackageNotFoundError:
        pass
    try:
        got = subprocess.run(["git", "describe", "--always", "--dirty", "--tags"], cwd=used.parent,
                             capture_output=True, text=True, timeout=20)
        commit = got.stdout.strip() if got.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        commit = ""
    return f"run from source, {commit or 'commit unknown'}"


def _build_row(label: str, b: dict) -> list[str]:
    return [label, b.get("version") or b.get("file", "?"), (b.get("commit") or "?")[:10],
            (b.get("sha256") or "?")[:16]]


def _table(head: list[str], rows: list[list]) -> list[str]:
    return ["| " + " | ".join(_md_cell(x) for x in row) + " |" for row in (head, ["---"] * len(head), *rows)]


def _client_changed_since(commit: str | None) -> str:
    """Whether the checkout's client differs from the one the build was made from."""
    if not commit or _git("cat-file", "-e", f"{commit}^{{commit}}") is None:
        return "The build's commit isn't in this checkout, so it wasn't compared with the current one."
    # From the repository's top, since git is run in Bullpen's folder
    changed = _git("diff", "--name-only", commit, "--", ":/Source", ":/Data", ":/Externals")
    if changed is None:
        return "The build couldn't be compared with the current checkout."
    if changed:
        return f"**The client's code has changed since this build** ({len(changed.splitlines())} files)."
    return "The client's code hasn't changed since this build."


def markdown(checks: list[Check], build: dict, not_tested: list[str],
             base: tuple[str, dict] | None = None, code: str = "", *, target: str | None = None,
             tests: list[Changed] | None = None, why: dict[str, str] | None = None) -> str:
    good = bool(checks) and all(c.result == "Passed" for c in checks)
    total, failed = sum(c.passed + c.failed for c in checks), sum(c.failed for c in checks)
    out = ["## Bullpen test summary", "",
           f"**{'Passed' if good else 'Not passed'}.** {total - failed} of {total} tests passed, "
           f"in {len(checks)} check{'' if len(checks) == 1 else 's'}.", ""]
    out += _table(["Check", "Result", "Passed", "Failed", "Skipped", "Notes"],
                  [[c.name, c.result, c.passed, c.failed, c.skipped, c.notes] for c in checks])
    for c in checks:
        if c.failures:
            out += ["", f"**{c.name}, failed:**", *(f"- {_md_cell(f)[:240]}" for f in c.failures[:SHOWN])]
            if len(c.failures) > SHOWN:
                out.append(f"- and {len(c.failures) - SHOWN} more")
    out += ["", "### Changed tests", "", *_changed_lines(tests, target, why or {})]
    out += ["", "### What it ran on", ""]
    out += _table(["Build", "Version", "Commit", "SHA-256"],
                  [_build_row("tested", build)] + ([_build_row(*base)] if base else []))
    b = bullpen_info()
    out += ["", *([f"- {code}"] if code else []),
            f"- **Bullpen:** {(b.get('commit') or '?')[:10]}{' with uncommitted changes' if b.get('dirty') else ''}",
            f"- **pyrio:** {pyrio_version()}, **Python:** {platform.python_version()}",
            f"- **System:** {platform.system()} {platform.version()} ({platform.machine()})",
            f"- **Summary made:** {time.strftime('%Y-%m-%d', time.gmtime())}",
            "", "### Not tested", "",
            *([f"- {_md_cell(x)}" for x in not_tested] or ["Not stated."])]
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bullpen.summary", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--binary", type=Path, required=True, help="the build the checks ran on")
    ap.add_argument("--check", action="append", default=[], metavar="NAME=FILE",
                    help="a check's saved output (repeatable)")
    ap.add_argument("--compare", type=Path, metavar="FOLDER", help="a compare run's --out")
    ap.add_argument("--target", metavar="BRANCH", help="the branch the work goes into, to list the tests it changes")
    ap.add_argument("--why", action="append", default=[], metavar="TEST=REASON", help="why a test changed (repeatable)")
    ap.add_argument("--not-tested", action="append", default=[], help="something nobody checked (repeatable)")
    ap.add_argument("--out", type=Path, help="write it here too")
    a = ap.parse_args(argv)
    if not a.check and not a.compare:
        ap.error("give at least one --check or --compare")
    build = build_info(a.binary)
    if "error" in build:
        ap.error(build["error"])
    checks, base = [], None
    if a.compare:
        c, base_build, label = read_compare(a.compare, build)
        checks.append(c)
        base = (label, base_build)
    for given in a.check:
        name, found, file = given.partition("=")
        if not found or not Path(file).is_file():
            ap.error(f"--check takes NAME=FILE, and the file has to exist: {given}")
        checks.append(read_check(name, Path(file).read_text(encoding="utf-8", errors="replace")))
    tests = changed_tests(a.target) if a.target else None
    why = {}
    for given in a.why:
        name, found, reason = given.partition("=")
        if not found or name not in [t.name for t in tests or []]:
            ap.error(f"--why takes TEST=REASON, for a test that changed: {given}")
        why[name] = reason
    text = markdown(checks, build, a.not_tested, base, _client_changed_since(build.get("commit")),
                    target=a.target, tests=tests, why=why)
    if a.out:
        a.out.write_text(text, encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    print(text, end="")
    return int(any(c.result != "Passed" for c in checks))


if __name__ == "__main__":
    sys.exit(main())
