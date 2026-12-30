"""Try many things from one moment of a game: emulators that are already there, going back to a
snapshot for each try.

    with Fork(hud, plan=[...]) as fork:              # plays the plan once in each emulator
    with Fork(movie=Movie.of(pen)) as fork:          # or gets them all to where a game is now
        outcomes = fork.map(lambda pen, x: ..., xs)  # each from the same moment, in parallel

A restored game goes on exactly as a fresh one would (snapshot_check.py), so what a try does is
what the same inputs do in a kept game.
"""

from __future__ import annotations

import os
import queue
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable

from . import msb, play
from .client import Bullpen, BullpenError

if TYPE_CHECKING:
    from bullpen.movie import Movie     # not from .movie, which test.py takes for code a game runs


def default_workers() -> int:
    """About as many emulators as a computer runs at full speed."""
    return int(os.environ.get("BULLPEN_WORKERS", max(1, (os.cpu_count() or 2) * 3 // 4)))


class Fork:
    def __init__(self, hud: Path | str | None = None, plan: list[dict] | None = None, *,
                 movie: Movie | None = None, workers: int | None = None,
                 binary: Path | None = None, log_dir: Path | None = None,
                 until: Callable[[Bullpen], Any] | None = None, **pen_args: Any):
        """until: gets a game from the end of the plan to the moment to fork at; by default, the
        next pitch being ready. movie: plays this from the boot instead, and forks where it ends (or
        where until gets to from there)."""
        if (hud is None) == (movie is None):
            raise BullpenError("a Fork needs a HUD or a movie")
        self.movie = movie
        self.hud, self.plan, self.workers = str(hud), list(plan or []), workers or default_workers()
        self.binary, self.log_dir, self.pen_args = binary, log_dir, pen_args
        self.until = until or (_next_pitch if movie is None else lambda pen: None)
        self.pens: list[Bullpen] = []
        self._free: queue.Queue[Bullpen] = queue.Queue()

    def _start(self, n: int) -> Bullpen:
        log_dir = Path(self.log_dir) / f"fork-{n}" if self.log_dir else None
        pen = (Bullpen(hud=self.hud, log_dir=log_dir, **self.pen_args) if self.movie is None else
               self.movie.emulator(log_dir=log_dir, **self.pen_args))
        if self.binary:
            pen.binary = Path(self.binary)
        pen.start()
        self.pens.append(pen)
        if self.movie is not None:
            self.movie.play(pen)
        if self.movie is None or self.plan:
            play.play_plan(pen, self.plan)
        self.until(pen)
        pen.snapshot("fork")
        self._free.put(pen)
        return pen

    def __enter__(self) -> "Fork":
        try:
            with ThreadPoolExecutor(self.workers) as pool:
                list(pool.map(self._start, range(self.workers)))
        except BaseException:
            self.close()
            raise
        return self

    def close(self) -> None:
        for pen in self.pens:
            pen.close()
        self.pens.clear()

    def __exit__(self, *exc) -> None:
        self.close()

    def map(self, do: Callable[[Bullpen, Any], Any], items: Iterable[Any],
            stop: Callable[[Any], bool] | None = None) -> list[Any]:
        """do(pen, item) for each item, each from the snapshot, in order. An item whose try raises
        a BullpenError gives that error as its result. With stop, no new try starts once a result
        satisfies it; the ones never tried give None."""
        stopped = False

        def one(item: Any) -> Any:
            nonlocal stopped
            if stopped:
                return None
            pen = self._free.get()
            try:
                pen.restore("fork")
                result = do(pen, item)
            except BullpenError as err:
                result = err
            finally:
                self._free.put(pen)
            if stop is not None and not isinstance(result, BullpenError) and stop(result):
                stopped = True
            return result

        with ThreadPoolExecutor(self.workers) as pool:
            return list(pool.map(one, items))


def _next_pitch(pen: Bullpen) -> None:
    if not msb.wait_for_pitch_ready(pen)["matched"]:
        raise BullpenError("no pitch to fork from")
