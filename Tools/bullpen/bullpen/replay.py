"""Run the stat tracker over recorded games, with no game, disc or emulation.

    python -m bullpen.replay record                    # play every kept game once, recording it
    python -m bullpen.replay check [--binary <build>]  # run a build's tracker over all of them

A recording is what the tracker reads, frame by frame (see BullpenRecording.h). check runs a build's
tracker over each one, compares every write with the ones made when it was recorded, and checks the
stats against the answer key. Every kept game takes about a second in all, so run it after each
change to the tracker. --allow and --changes say what a change is meant to do, as in compare.

What it can't see: anything outside the tracker (the game, Gecko codes, menus, the HUD loader), so
play the games with compare before a merge. A tracker that reads memory the recordings don't have
fails with its address; run tracker_memory, then record again.

A recording holds the game's state, so keep them out of the repo: they go in recordings/, which git
ignores.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import answer_key, capture, changes, compare, games
from .client import BullpenError, _default_binary, _ensure_sys_dir

RECORDINGS = Path(__file__).resolve().parents[1] / "recordings"


@dataclass
class Result:
    name: str
    problems: list[str] = field(default_factory=list)
    wrong: list[str] = field(default_factory=list)      # the problems that aren't only a difference
    intended: int = 0
    writes: int = 0
    seconds: float = 0.0


def record(game: games.Game, binary: Path, out: Path) -> str | None:
    """Play a game and keep its recording, the writes it made and the game's own log. Returns what
    went wrong, if anything."""
    folder = Path(out) / game.name
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    run = games.record(game, binary, folder, "played", recording=folder / "tracker.rec")
    if run.error:
        return run.error
    for name, source in (("hud.json", game.hud), ("game_log.json", folder / "played" / "game_log.json")):
        if source.exists():
            shutil.copy(source, folder / name)
    shutil.copytree(run.capture_dir, folder / "capture")
    failed = games.check_expectations(game, run.writes(), run.log())
    shutil.rmtree(folder / "played")
    return f"expectation failed: {failed[0]}" if failed else None


def run_tracker(folder: Path, binary: Path, out: Path) -> list[capture.Write]:
    """What a build's tracker writes for a recording."""
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    # A popup would wait for a click until the timeout. What it says still goes to the log
    (out / "user" / "Config").mkdir(parents=True)
    (out / "user" / "Config" / "Dolphin.ini").write_text("[Interface]\nUsePanicHandlers = False\n")
    args = [str(Path(binary).resolve()), "-u", str(out / "user"), "--bullpen-replay",
            str(folder / "tracker.rec"), "--bullpen-capture", str((out / "capture").resolve())]
    if (folder / "hud.json").exists():
        args += ["--bullpen-hud", str(folder / "hud.json")]
    with open(out / "stdout.log", "w") as log:
        done = subprocess.run(args, stdout=log, stderr=subprocess.PIPE, text=True, timeout=120)
    if done.returncode != 0:
        lines = [line for line in done.stderr.splitlines() if line.startswith("Bullpen:")]
        raise BullpenError(lines[-1] if lines else f"the emulator exited with {done.returncode}")
    return capture.load(out / "capture")


def check(folder: Path, binary: Path, out: Path, opts: compare.Options) -> Result:
    folder = Path(folder)
    result = Result(folder.name)
    started = time.time()
    try:
        writes = run_tracker(folder, binary, Path(out) / folder.name)
    except (BullpenError, subprocess.TimeoutExpired) as e:
        result.problems = result.wrong = [str(e)]
        return result
    base = capture.load(folder / "capture")
    result.writes = len(writes)
    differences, intended, _ = compare.compare_writes(base, writes, opts, folder.name)
    result.intended = len(intended)

    def wrong(ws: list[capture.Write]) -> list[str]:
        files = [w for w in ws if w.group == "stat" and w.name.startswith("decoded.")]
        if not files:
            return []
        log = folder / "game_log.json"
        log = json.loads(log.read_text()) if log.exists() else None
        return [str(p) for p in answer_key.check_text(files[-1].text, log)]
    known = wrong(base)
    result.wrong = [f"answer key: {p}" for p in wrong(writes) if p not in known] + compare.run_problems(writes)
    result.problems = result.wrong + compare.grouped(differences)
    result.seconds = time.time() - started
    return result


def check_all(binary: Path, recordings: Path, out: Path, opts: compare.Options | None = None,
              only: list[str] | None = None, jobs: int | None = None) -> list[Result]:
    folders = [f.parent for f in sorted(Path(recordings).glob("*/tracker.rec"))
               if not only or f.parent.name in only]
    if not folders:
        raise BullpenError(f"no recordings in {recordings}; make them with python -m bullpen.replay record")
    _ensure_sys_dir(Path(binary))
    with ThreadPoolExecutor(jobs or os.cpu_count()) as pool:
        return list(pool.map(lambda f: check(f, binary, out, opts or compare.Options()), folders))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("record", "check"))
    ap.add_argument("--binary", type=Path)
    ap.add_argument("--recordings", type=Path, default=RECORDINGS)
    ap.add_argument("--only", action="append")
    ap.add_argument("--out", type=Path, default=Path("bullpen-replay"))
    ap.add_argument("--allow", action="append", default=[])
    ap.add_argument("--changes", type=Path)
    ap.add_argument("--jobs", type=int)
    a = ap.parse_args(argv)
    binary = a.binary or _default_binary()
    started = time.time()
    failed = 0
    if a.command == "record":
        todo = games.load_all(only=a.only)
        with ThreadPoolExecutor(a.jobs or max(1, (os.cpu_count() or 2) * 3 // 4)) as pool:
            for game, error in zip(todo, pool.map(lambda g: record(g, binary, a.recordings), todo)):
                failed += error is not None
                print(f"{'FAIL' if error else 'ok':4}  {game.name}{': ' + error if error else ''}", flush=True)
        print(f"{len(todo) - failed} of {len(todo)} games recorded in {a.recordings} "
              f"({time.time() - started:.1f} s)")
        return 1 if failed else 0
    opts = compare.Options(allow=a.allow)
    if a.changes:
        opts.manifest = changes.load(a.changes)
    results = check_all(binary, a.recordings, a.out, opts, a.only, a.jobs)
    for r in results:
        failed += bool(r.problems)
        intended = f", {r.intended} intended difference(s)" if r.intended else ""
        print(f"{'FAIL' if r.problems else 'ok':4}  {r.name} ({r.writes} writes{intended})")
        for p in r.problems[:12]:
            print(f"      {p[:240]}")
        if len(r.problems) > 12:
            print(f"      and {len(r.problems) - 12} more")
    print(f"{len(results) - failed} of {len(results)} recordings replayed as expected "
          f"({time.time() - started:.1f} s)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
