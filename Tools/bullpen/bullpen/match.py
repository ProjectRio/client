"""Whole games between two programs, checked as they end.

    python -m bullpen.match --games 12 --innings 3

Plays Solid against Solid (or your own: --home mine:Player) from the first pitch to the stat file, several games
at once, each with other teams and other luck. Natural games find what planned ones don't think of: every stat
file goes through the answer key, and a game with a problem leaves its movie to play back.
"""

from __future__ import annotations

import argparse
import importlib
import json
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

from . import answer_key, env, msb, observe, play, rng, statfile
from .client import Bullpen, BullpenError
from .fork import default_workers
from .movie import Movie
from .players import Player, Solid


# A minute and a half without a pitch, or of one play, and somebody isn't playing
STUCK = 5400


@dataclass
class Match:
    score: tuple[int, int]
    """Away, home. Player 1's team bats first."""
    innings: int
    stat: dict
    """The decoded stat file."""
    movie: Movie
    frames: int
    seconds: float
    problems: list[answer_key.Problem] = field(default_factory=list)

    def __str__(self) -> str:
        return (f"{self.score[0]}-{self.score[1]} in {self.innings}, {len(self.stat.get('Events', []))} events, "
                f"{self.frames} frames, {self.seconds} s" + "".join(f"\n    {p}" for p in self.problems))


def match(hud: Any, players: tuple[Player, Player], *, seed: int = 0, max_frames: int = 400000,
          watch: Callable[[observe.Look], None] | None = None, **pen_args: Any) -> Match:
    """Play a game out from its HUD. watch is shown every Look the players get. pen_args go to Bullpen."""
    if sorted(p.port for p in players) != [0, 1]:
        raise BullpenError("one player needs port 0 and the other port 1")
    started = time.monotonic()
    with Bullpen(hud=str(hud), **{"no_replays": True, **pen_args}) as pen:
        msb.wait_for_game_start(pen)
        rng.seed(pen, seed)
        for p in players:
            p.reset(seed)
        now = env.skip(pen, observe.look(pen))
        moved = now.frame   # when play last went from one phase to the next
        phase = now.phase
        while now.phase != "over":
            if now.phase != phase:
                moved, phase = now.frame, now.phase
            if now.frame - moved > STUCK or now.frame > max_frames:
                raise BullpenError(f"nothing has happened for {now.frame - moved} frames (does the pitcher pitch, and "
                                   f"somebody field?): {now.state.short()}")
            if watch:
                watch(now)
            now = env.skip(pen, env.tick(pen, now, players))
        pen.pad_clear()
        log = answer_key.read_game_log(pen)
        path = play.finish_game(pen)
        movie = Movie.of(pen)
        text = path.read_text(encoding="utf-8")
        problems = answer_key.check_text(text, log)
        try:
            stat = statfile.load(path)
        except ValueError:
            stat = {}
        s = now.state
        return Match((s.away_score, s.home_score), s.inning, stat, movie, now.frame,
                     round(time.monotonic() - started, 1), problems)


def series(games: int, *, innings: int = 3, seed: int = 0, away: Callable[[int], Player] = Solid,
           home: Callable[[int], Player] = Solid, workers: int | None = None, out: Path | None = None,
           ) -> Iterator[tuple[int, Match | BullpenError]]:
    """Games at once, each with the teams, stadium and luck of its seed: (seed, how it went), in order. With
    out, a game with a problem leaves its movie and stat file there."""
    from .hud import boot_hud
    folder = Path(tempfile.mkdtemp(prefix="bullpen-match-"))

    def one(n: int) -> Match | BullpenError:
        (folder / str(n)).mkdir()
        hud = boot_hud(folder / str(n), innings_selected=innings, inning=1, half="top", outs=0, batter=0,
                       seed=n, stadium=n % 6, home_player="Bullpen 2")
        try:
            m = match(hud, (away(0), home(1)), seed=n)
        except BullpenError as err:
            return err
        if m.problems and out:
            out.mkdir(parents=True, exist_ok=True)
            m.movie.save(out / f"{n}.movie")
            (out / f"{n}.json").write_text(json.dumps(m.stat, indent=1), encoding="utf-8")
        return m
    try:
        with ThreadPoolExecutor(workers or default_workers()) as pool:
            yield from zip(range(seed, seed + games), pool.map(one, range(seed, seed + games)))
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _player(name: str) -> Callable[[int], Player]:
    """ "solid", or a class in a module of yours: "mine:Player"."""
    if name == "solid":
        return Solid
    module, _, cls = name.partition(":")
    sys.path.insert(0, "")
    return getattr(importlib.import_module(module), cls or "Player")


def main() -> int:
    ap = argparse.ArgumentParser(prog="python -m bullpen.match", description=__doc__.split("\n\n")[0])
    ap.add_argument("--games", type=int, default=default_workers())
    ap.add_argument("--innings", type=int, default=3)
    ap.add_argument("--seed", type=int, default=0, help="the first game's; the others count up from it")
    ap.add_argument("--away", default="solid", help="player 1: solid, or module:Class")
    ap.add_argument("--home", default="solid", help="player 2")
    ap.add_argument("--workers", type=int, default=default_workers())
    ap.add_argument("--out", type=Path, default=Path("bullpen-runs/matches"),
                    help="where a game with a problem leaves its movie and stat file")
    args = ap.parse_args()
    bad = 0
    for seed, m in series(args.games, innings=args.innings, seed=args.seed, away=_player(args.away),
                          home=_player(args.home), workers=args.workers, out=args.out):
        if isinstance(m, BullpenError):
            bad += 1
            print(f"game {seed}: {m}", flush=True)
            continue
        bad += bool(m.problems)
        print(f"game {seed}: {m}", flush=True)
    if bad:
        print(f"{bad} of {args.games} games had a problem" + (f"; movies in {args.out}" if args.out.exists() else ""))
    return int(bool(bad))


if __name__ == "__main__":
    sys.exit(main())
