"""The game as something to practise on: reset, act, see what happened and what it was worth.

    with Env(hud, port=0, opponent=Solid(1)) as env:
        seen, info = env.reset(seed=1)
        done = False
        while not done:
            seen, reward, ended, cut_short, info = env.step(choose(seen))
            done = ended or cut_short

The calls and what they give are Gymnasium's, without needing it: any learner written for that takes an Env as it
is. `seen` is a fixed list of numbers (observe.FEATURES names them), and info["look"] the whole game, for a program
that would rather read it. An action is a number into env.actions, or a pad.

An episode starts from the same moment each time, with the luck and the opponent's choices that go with its seed,
so an episode can be played again. Envs runs several at once.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterable

from . import msb, observe, rng
from .client import Bullpen, BullpenError
from .fork import default_workers
from .movie import Movie
from .msb import A, cond
from .observe import Look
from .players import Player
from .search import STICKS

# Everything a player does in a match, as pads: the stick each way, alone and with each button that takes one
ACTIONS: list[dict | None] = [None] + [
    {"buttons": b, "stick": s} for b in ([], ["A"], ["B"], ["X"], ["Y"]) for s in ((128, 128), *STICKS.values())
    if b or s != (128, 128)] + [{"buttons": ["R", "A"]}]

# How many frames to go before asking the players again
PACE = {"ready": 3, "windup": 1, "pitch": 1, "live": 1}

Until = Callable[[Look, Look], bool]


def _half(start: Look, now: Look) -> bool:
    return (now.state.inning, now.state.half) != (start.state.inning, start.state.half)


# When an episode is over, given how it started. The game being over always ends it
UNTIL: dict[str, Until] = {
    "pitch": lambda start, now: now.phase == "ready",    # only asked once play has moved on
    "batter": lambda start, now: now.phase == "ready" and (
        _half(start, now) or now.batter.char != start.batter.char),
    "half": lambda start, now: now.phase == "ready" and _half(start, now),
    "game": lambda start, now: False,
}


def lead(look: Look, team: int) -> int:
    """How many runs a team is up by. The away team is player 1's, as boot_hud sets a game up."""
    s = look.state
    return (s.away_score - s.home_score) * (1 if team == 0 else -1)


def skip(pen: Bullpen, now: Look, max_frames: int = 6000) -> Look:
    """Past the fades, walk-ups and replays, to where a controller can do something, or the game is over."""
    ran = 0
    while now.phase == "between":
        if ran >= max_frames:
            raise BullpenError(f"nothing to do for {ran} frames: {now.state.short()}")
        n = min(600, max_frames - ran)
        before = now.frame
        now = observe.step(pen, n, {0: None, 1: None}, until=[
            cond(A.PitcherActionState, msb.PRE_PITCH), cond(A.GameControlStateCurr, msb.LIVE_BALL),
            cond(A.GameControlStateCurr, msb.END_OF_GAME), cond(A.GameControlStateCurr, msb.MVP)])
        if now.phase == "between":     # ready on the mound, with the scene still coming up
            now = observe.step(pen, 2)
        ran += now.frame - before
    return now


def tick(pen: Bullpen, now: Look, players: Iterable[Player], frames: int | None = None,
         pads: dict[int, dict | None] | None = None) -> Look:
    """Ask each player what to hold, and go on: to the next time they should be asked, or so many frames."""
    held = dict(pads or {})
    for p in players:
        held[p.port] = p.act(now)
    return observe.step(pen, frames or PACE.get(now.phase, 1), held)


class Env:
    """One game to act in, from one controller.

    until: when an episode is over: "pitch" (the next pitch is ready), "batter", "half", "game", or a function of
    the Looks at the start and now. reward: a function of the Looks before and after a step and the port; by
    default, runs. frames: how long an action is held. moment: gets the game to where episodes start (by default,
    the first pitch being ready). pen_args go to Bullpen."""

    def __init__(self, hud: Any, port: int = 0, opponent: Player | None = None, *, until: str | Until = "pitch",
                 reward: Callable[[Look, Look, int], float] | None = None, frames: int = 2,
                 actions: list[dict | None] | None = None, max_frames: int = 20000,
                 moment: Callable[[Bullpen], Any] | None = None, **pen_args: Any):
        if opponent is not None and opponent.port == port:
            raise BullpenError(f"the opponent has the learner's controller, {port}")
        if isinstance(until, str) and until not in UNTIL:
            raise BullpenError(f"until is {', '.join(UNTIL)} or a function, not {until}")
        self.pen = Bullpen(hud=str(hud), **pen_args)
        self.port, self.opponent = port, opponent or Player(1 - port)
        self.until = UNTIL[until] if isinstance(until, str) else until
        self.reward = reward or (lambda was, now, port: lead(now, port) - lead(was, port))
        self.frames, self.max_frames, self.moment = frames, max_frames, moment
        self.actions = actions if actions is not None else ACTIONS
        self.now: Look | None = None
        self._start: Look | None = None
        self._moved = False

    @property
    def features(self) -> list[str]:
        return observe.FEATURES

    def start(self) -> "Env":
        self.pen.start()
        try:
            msb.wait_for_game_start(self.pen)
            (self.moment or msb.wait_for_pitch_ready)(self.pen)
            self.pen.snapshot("episode")
        except BaseException:
            self.close()
            raise
        return self

    def close(self) -> None:
        self.pen.close()

    def __enter__(self) -> "Env":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _info(self) -> dict:
        return {"look": self.now, "frame": self.now.frame, "phase": self.now.phase}

    def reset(self, *, seed: int | None = None, options: dict | None = None) -> tuple[list[float], dict]:
        """Back to the start. With a seed, the game's luck and the opponent's choices are that seed's; without
        one, the luck is the snapshot's own."""
        if self.pen.proc is None:
            self.start()
        self.pen.restore("episode")
        if seed is not None:
            rng.seed(self.pen, seed)
        self.opponent.reset(seed)
        self.now = self._start = skip(self.pen, observe.look(self.pen))
        self._moved = False
        return self.now.features(), self._info()

    def step(self, action: int | dict | None) -> tuple[list[float], float, bool, bool, dict]:
        """Hold it for `frames` frames, or until play stops; then on to where there's something to do again."""
        if self.now is None:
            raise BullpenError("reset() the environment first")
        pad = action if action is None or isinstance(action, dict) else self.actions[int(action)]
        was = self.now
        left = self.frames
        while left > 0 and self.now.phase not in ("between", "over"):
            n = min(left, PACE.get(self.now.phase, 1))
            self.now = tick(self.pen, self.now, [self.opponent], n, {self.port: pad})
            left -= n
        self.now = skip(self.pen, self.now)
        self._moved = self._moved or self.now.phase != self._start.phase
        ended = self.now.phase == "over" or self._moved and self.until(self._start, self.now)
        cut_short = not ended and self.now.frame - self._start.frame >= self.max_frames
        return (self.now.features(), float(self.reward(was, self.now, self.port)), bool(ended), cut_short,
                self._info())

    def movie(self) -> Movie:
        """The game so far, from its boot: a try worth keeping."""
        return Movie.of(self.pen)


class Envs:
    """Several at once, in step: reset() and step() take and give a list, one for each. An episode that ends
    starts again by itself, with a new seed; the step's info keeps its last sight as info["last"].

    make: a function of the environment's number that gives an Env."""

    def __init__(self, make: Callable[[int], Env], count: int | None = None):
        self.envs = [make(i) for i in range(count or default_workers())]
        self._pool = ThreadPoolExecutor(len(self.envs))
        self._seeds = [0] * len(self.envs)

    def __len__(self) -> int:
        return len(self.envs)

    def __enter__(self) -> "Envs":
        try:
            list(self._pool.map(Env.start, self.envs))
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        for env in self.envs:
            env.close()
        self._pool.shutdown()

    def reset(self, *, seed: int = 0) -> tuple[list[list[float]], list[dict]]:
        self._seeds = [seed + i for i in range(len(self.envs))]
        out = list(self._pool.map(lambda e, s: e.reset(seed=s), self.envs, self._seeds))
        return [o[0] for o in out], [o[1] for o in out]

    def step(self, actions: Iterable[Any]) -> tuple[list, list[float], list[bool], list[bool], list[dict]]:
        def one(i: int, action: Any) -> tuple:
            env = self.envs[i]
            seen, reward, ended, cut_short, info = env.step(action)
            if ended or cut_short:
                self._seeds[i] += len(self.envs)
                last = {"seen": seen, **info}
                seen, info = env.reset(seed=self._seeds[i])
                info["last"] = last
            return seen, reward, ended, cut_short, info
        actions = list(actions)
        if len(actions) != len(self.envs):
            raise BullpenError(f"{len(self.envs)} environments need as many actions, not {len(actions)}")
        out = list(self._pool.map(one, range(len(self.envs)), actions))
        return tuple(map(list, zip(*out)))
