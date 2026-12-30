"""Check that a snapshot really is the whole game: played from one, a kept game must come out
exactly as it does from a fresh boot, every write, value and frame.

    python -m bullpen.snapshot_check [--binary <build>] [--game single] [--out bullpen-snapshots]

Each game is played from a fresh boot, then in one emulator from a snapshot at its first at-bat, then
again after restoring it (the first play has gone all the way to the stat file by then, so anything
the restore misses shows). It also asks for the stat file mid-game, which must neither change the
game nor disagree with the real stat file about the events played so far.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import capture, compare, games, msb, play
from .client import Bullpen, BullpenError, _default_binary

DEFAULT_GAMES = ["single", "walk_off_no_replays", "pickoff_out", "pause_mid_at_bat"]


def _differences(base: list[capture.Write], new: list[capture.Write]) -> list[str]:
    if not new:
        return ["nothing was captured"]
    return [f.describe() for f in compare.compare_writes(base, new, compare.Options())[0]]


def check(game: games.Game, binary: Path, out: Path) -> tuple[list[str], str]:
    """(problems, timing) for one game."""
    try:
        return _check(game, binary, out)
    except BullpenError as err:   # a game that can't run fails, and the rest still run
        return [str(err)], ""


def _check(game: games.Game, binary: Path, out: Path) -> tuple[list[str], str]:
    out = Path(out) / game.name
    fresh = games.record(game, binary, out, "fresh")
    if fresh.error:
        return [f"fresh boot: {fresh.error}"], ""
    base = fresh.writes()
    problems: list[str] = []
    times = []
    with Bullpen(hud=str(game.hud), binary=Path(binary), log_dir=out / "forked", **game.pen) as pen:
        msb.wait_for_game_start(pen)
        pen.snapshot("start")
        for label in ("from the snapshot", "restored", "restored, with stats"):
            started = time.time()
            pen.restore("start")
            folder = out / label.replace(" ", "_").replace(",", "")
            pen.start_capture(folder)
            early = None
            play.play_plan(pen, game.plan)
            if label.endswith("stats") and not play.game_over(pen):
                play.play_step(pen, {"do": "take", "middle": True})
                if not play.game_over(pen):
                    early = pen.stats()
            play.finish_game(pen)
            pen.run(frames=60)
            pen.start_capture(None)
            times.append(time.time() - started)
            writes = capture.load(folder)
            problems += [f"{label}: {d}" for d in _differences(base, writes)]
            ended = [w.text for w in writes if w.stream.startswith("stat/decoded")]
            if early is not None and ended:
                final = json.loads(ended[-1])
                n = len(early["Events"])
                if early["Events"] != final["Events"][:n]:
                    problems.append(f"{label}: the first {n} events asked for early differ from the "
                                    "real stat file's")
    return problems, f"fresh {fresh.seconds} s, forked " + ", ".join(f"{t:.1f} s" for t in times)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--binary", type=Path, default=None)
    ap.add_argument("--game", action="append")
    ap.add_argument("--out", type=Path, default=Path("bullpen-snapshots"))
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    a = ap.parse_args(argv)
    binary = a.binary or _default_binary()
    todo = games.load_all(only=a.game or DEFAULT_GAMES)
    failed = 0
    with ThreadPoolExecutor(a.jobs) as pool:
        for game, (problems, timing) in zip(todo, pool.map(lambda g: check(g, binary, a.out), todo)):
            failed += bool(problems)
            print(f"{'FAIL' if problems else 'PASS'}  {game.name}  ({timing})")
            for p in problems[:12]:
                print(f"      {p}")
            if len(problems) > 12:
                print(f"      and {len(problems) - 12} more")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
