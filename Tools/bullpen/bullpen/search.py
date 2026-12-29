"""Search for inputs that reach a goal, from one moment of a game.

    with Fork(hud, until=at_contact) as fork:
        found = search(fork, reach(lambda now: now.state.outs_during_play > 0), ports=[1], frames=240)
    found.movie.save("out.movie")

A try holds the pads of `ports` through so many frames. The search keeps the best tries so far, changes them a
little (another press, a boundary moved, one player's inputs with another's) and tries again, in every emulator of
the Fork at once. The same seed always finds the same thing, however many emulators there are.

A goal is any function from the tries' Looks to a score, higher being better; reach() makes the usual one, "as
soon as possible". What it finds is then cut down to the inputs that matter.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from . import observe
from .client import Bullpen, BullpenError
from .fork import Fork
from .movie import NOBODY, Movie, Pads, _runs, pack
from .observe import Look

Goal = Callable[[list[Look]], Any]
# One controller's inputs: [frames, what it holds], end to end
Line = list[tuple[int, int]]

_DIAGONAL = 218, 38     # 90 of 127 each way
STICKS = {"right": (255, 128), "up right": (_DIAGONAL[0], _DIAGONAL[0]), "up": (128, 255),
          "up left": (_DIAGONAL[1], _DIAGONAL[0]), "left": (0, 128), "down left": (_DIAGONAL[1], _DIAGONAL[1]),
          "down": (128, 0), "down right": (_DIAGONAL[0], _DIAGONAL[1])}
# What there is to do with a live ball: run anywhere, sprint, throw, dive or jump; send or call back runners
FIELDING = [None] + [{"stick": s, "buttons": b} for s in STICKS.values() for b in ([], ["B"], ["A"])] + [{"buttons": ["A"]}]
RUNNING = [None] + [{"buttons": [b]} for b in "XYAB"] + [{"buttons": [b], "stick": s} for b in "XY"
                                                         for s in (STICKS["right"], STICKS["up"], STICKS["left"],
                                                                   STICKS["down"])]


class reach:
    """A goal: as soon as possible, get to where when(look) is true. Until some try does, the best is the one
    that got closest: the most closer(look) came to on any frame."""

    def __init__(self, when: Callable[[Look], bool], closer: Callable[[Look], float] | None = None):
        self.when, self.closer = when, closer

    def __call__(self, looks: list[Look]) -> tuple:
        for look in looks:
            if self.when(look):
                return (1, looks[0].frame - look.frame)
        return (0, max((self.closer(look) for look in looks), default=0) if self.closer else 0)


@dataclass
class Found:
    score: Any
    lines: dict[int, Line]
    """What each controller held, as [frames, pad] (movie.unpack reads one)."""
    movie: Movie
    """The whole game from its boot to the end of the try, to save, edit and play back."""
    looks: list[Look]
    tries: int = 0
    seconds: float = 0
    history: list[tuple[int, Any]] = field(default_factory=list)
    """[tries so far, the score] each time it got better."""

    @property
    def reached(self) -> bool:
        """For a reach() goal: whether it got there."""
        return isinstance(self.score, tuple) and self.score[0] == 1

    @property
    def frames(self) -> int | None:
        """For a reach() goal: how many frames after the first it took."""
        return -self.score[1] if self.reached else None


def _pads(lines: dict[int, Line], frames: int) -> list[Pads]:
    ports = [list(NOBODY) for _ in range(frames)]
    for port, line in lines.items():
        at = 0
        for n, pad in line:
            for f in range(at, min(at + n, frames)):
                ports[f][port] = pad
            at += n
    return [tuple(p) for p in ports]


def _join(line: Iterable[tuple[int, int]]) -> Line:
    out: Line = []
    for n, pad in line:
        if n <= 0:
            continue
        if out and out[-1][1] == pad:
            out[-1] = (out[-1][0] + n, pad)
        else:
            out.append((n, pad))
    return out


def attempt(pen: Bullpen, lines: dict[int, Line], frames: int, every: int = 1,
            when: Callable[[Look], bool] | None = None) -> list[Look]:
    """Play the lines from where the game is, looking at every frame (or every nth). With when, it ends
    within 40 looks of that being true."""
    pen.play_pads([[n, "".join(f"{v:016x}" for v in p)] for n, p in _runs(_pads(lines, frames))])
    looks: list[Look] = []
    while frames > 0:
        n = min(frames, 40 * every)
        now = observe.watch(pen, n, every)
        looks += now
        frames -= n
        if when and any(when(look) for look in now):
            break
    return looks


class _Changes:
    def __init__(self, rng: random.Random, moves: dict[int, list[int]], frames: int):
        self.rng, self.moves, self.frames = rng, moves, frames

    def fresh(self) -> dict[int, Line]:
        return {port: self._line(moves) for port, moves in self.moves.items()}

    def _line(self, moves: list[int]) -> Line:
        line, left = [], self.frames
        while left > 0:
            n = min(left, self.rng.choice((1, 2, 3, 5, 8, 13, 21, 34, 55)))
            line.append((n, self.rng.choice(moves)))
            left -= n
        return _join(line)

    def change(self, lines: dict[int, Line], other: dict[int, Line]) -> dict[int, Line]:
        out = dict(lines)
        for _ in range(self.rng.choice((1, 1, 2, 4))):
            port = self.rng.choice(sorted(out))
            how = self.rng.random()
            if how < 0.15:      # one's start with the other's end
                cut = self.rng.randrange(self.frames)
                out[port] = _join(_cut(out[port], 0, cut) + _cut(other[port], cut, self.frames))
            elif how < 0.55:    # something else for a while
                at = self.rng.randrange(self.frames)
                n = min(self.frames - at, self.rng.choice((1, 2, 3, 5, 8, 13, 21, 34)))
                out[port] = _join(_cut(out[port], 0, at) + [(n, self.rng.choice(self.moves[port]))]
                                  + _cut(out[port], at + n, self.frames))
            else:               # the same presses a little sooner, later, longer or shorter
                line = list(out[port])
                i = self.rng.randrange(len(line))
                by = self.rng.choice((-8, -3, -2, -1, 1, 2, 3, 8))
                line[i] = (max(0, line[i][0] + by), line[i][1])
                if how > 0.8 and i + 1 < len(line):
                    line[i + 1] = (max(0, line[i + 1][0] - by), line[i + 1][1])
                out[port] = _join(_cut(line + [(self.frames, line[-1][1])], 0, self.frames))
        return out


def _cut(line: Line, start: int, stop: int) -> Line:
    out, at = [], 0
    for n, pad in line:
        a, b = max(at, start), min(at + n, stop)
        if b > a:
            out.append((b - a, pad))
        at += n
    return out


def search(fork: Fork, goal: Goal, *, ports: Iterable[int], frames: int,
           moves: list[dict | None] | dict[int, list[dict | None]] | None = None,
           begin: list[dict[int, Line]] | None = None, tries: int = 1000, seconds: float = 60, enough: Any = None,
           patience: int | None = None, keep: int = 8, batch: int = 32, every: int = 1, seed: int = 0,
           tidy: bool = True, report: Callable[[int, Any], None] | None = None) -> Found:
    """Find inputs for `ports`, over `frames` frames from the Fork's moment, that `goal` scores highest.

    moves: what a controller may hold, as pads ({"buttons": ["A"], "stick": [255, 128]}, None nothing), one list
    for all or one a port. By default the batting team's port gets RUNNING and the other FIELDING, which suits a
    live ball. begin: lines to start from, such as another search's found.lines.
    It ends after so many tries or seconds, once a score is `enough`, or after `patience` tries with nothing
    better. A search that seconds end depends on the computer's speed; the others don't.
    every: look at every nth frame only, which is quicker; the goal then sees only those."""
    started = time.monotonic()
    ports = sorted(set(ports))
    if not ports or frames < 1:
        raise BullpenError("a search needs a controller and some frames")
    if moves is None:
        batting = fork.map(lambda pen, _: observe.look(pen).batting, [0])[0]
        moves = {p: RUNNING if p == batting else FIELDING for p in ports}
    elif not isinstance(moves, dict):
        moves = {p: moves for p in ports}
    rng = random.Random(seed)
    changes = _Changes(rng, {p: sorted({pack(m) for m in moves[p]}) for p in ports}, frames)
    seen: set = set()
    best: list[tuple[Any, int, dict[int, Line]]] = []   # by score, then the earlier try
    count, better_at = 0, 0
    history: list[tuple[int, Any]] = []

    def score_all(candidates: list[dict[int, Line]]) -> list[Any]:
        # Nothing that gets there much later than the best so far is worth playing out
        far = frames
        if isinstance(goal, reach) and best and best[0][0][0] == 1:
            far = min(frames, int(-best[0][0][1] * 1.2) + 2 * every)
        results = fork.map(lambda pen, lines: goal(attempt(pen, lines, far, every, getattr(goal, "when", None))), candidates)
        for r in results:
            if isinstance(r, BullpenError):
                raise r
        return results

    queue = [{p: _cut(_join(b.get(p, []) + [(frames, NOBODY[0])]), 0, frames) for p in ports} for b in begin or []]
    queue.append({p: [(frames, NOBODY[0])] for p in ports})     # doing nothing comes first
    while count < tries and time.monotonic() - started < seconds:
        for _ in range(50 * batch):
            if len(queue) >= min(batch, tries - count):
                break
            if len(best) < keep or rng.random() < 0.1:
                queue.append(changes.fresh())
            else:       # the better ones have more children
                a, b = (best[min(int(rng.expovariate(0.5)), len(best) - 1)][2] for _ in range(2))
                queue.append(changes.change(a, b))
            key = repr(sorted(queue[-1].items()))
            if key in seen:
                queue.pop()
            seen.add(key)
        if not queue:
            break
        now, queue = queue[:batch], queue[batch:]
        for lines, score in zip(now, score_all(now)):
            count += 1
            if not history or score > history[-1][1]:
                history.append((count, score))
                better_at = count
                if report:
                    report(count, score)
            best.append((score, count, lines))
        best.sort(key=lambda b: b[1])
        best.sort(key=lambda b: b[0], reverse=True)
        del best[keep:]
        if enough is not None and best[0][0] >= enough or patience and count - better_at >= patience:
            break
    score, _, lines = best[0]
    if tidy:
        lines, extra = simplify(fork, lines, score, score_all, frames)
        count += extra

    def last(pen: Bullpen, _: Any) -> tuple[Movie, list[Look]]:
        looks = attempt(pen, lines, frames, when=getattr(goal, "when", None))
        return Movie.of(pen), looks
    movie, looks = fork.map(last, [0])[0]
    return Found(score, lines, movie, looks, count, round(time.monotonic() - started, 1), history)


def simplify(fork: Fork, lines: dict[int, Line], score: Any,
             score_all: Callable[[list[dict[int, Line]]], list[Any]], frames: int) -> tuple[dict[int, Line], int]:
    """Let go of whatever doesn't matter: every press that can go without a worse score."""
    tries = 0
    neutral = NOBODY[0]
    while True:
        without = []
        for port, line in sorted(lines.items()):
            for i, (n, pad) in enumerate(line):
                if pad != neutral:
                    without.append({**lines, port: _join(line[:i] + [(n, neutral)] + line[i + 1:])})
        scores = score_all(without) if without else []
        tries += len(without)
        good = [w for w, s in zip(without, scores) if s >= score]
        if not good:
            return lines, tries
        # All of them at once, if they don't lean on each other; else one, and look again
        together = {p: _join(_merge([g[p] for g in good], lines[p], frames)) for p in lines}
        if len(good) > 1:
            tries += 1
            if score_all([together])[0] >= score:
                lines = together
                continue
        lines = good[0]


def _merge(options: list[Line], line: Line, frames: int) -> Line:
    """Neutral wherever any option is, and the line elsewhere."""
    held = [pad for n, pad in line for _ in range(n)][:frames]
    for option in options:
        at = 0
        for n, pad in option:
            if pad == NOBODY[0]:
                held[at:at + n] = [pad] * len(held[at:at + n])
            at += n
    return _join((1, pad) for pad in held)
