"""The whole game at one frame, read in one go.

    now = look(pen)                                   # as it is
    now = step(pen, 1, {0: {"buttons": ["A"]}})       # act for a frame, then look
    for now in watch(pen, 300): ...                   # every frame of a stretch, in one round trip

A Look holds the game's own memory for that frame (all its match structures sit side by side, about
16 KB), and works out what it's asked for from that: now.ball, now.fielders, now.batter, and so on. It
answers read() and read_bytes() as the emulator does, so any reader that takes a Bullpen takes a Look.
"""

from __future__ import annotations

import operator
import struct
from dataclasses import asdict, dataclass
from functools import cached_property
from typing import Any, Callable

from . import batting, fielding, msb
from .client import Bullpen, BullpenError
from .msb import A

# g_Runners, g_Fielders, g_Batter, g_Pitcher, g_Ball, g_RunningLogic, g_FieldingLogic, g_Scores,
# g_BallsStrikesOuts, g_GameLogic and the start of g_AiLogic, end to end, then what sits elsewhere
BLOCKS: list[tuple[int, int]] = [
    (msb.G_RUNNERS, msb.G_AILOGIC + 0x60 - msb.G_RUNNERS),
    (0x800E8740, 0x40),        # the controllers' ports, and which part of the game is loaded
    (A.PitchThrown, 1), (A.NumOutsDuringPlay, 1), (A.FinalResult, 1), (A.IsPaused, 1),
]

RUNNING = {0: "none", 1: "forward", 2: "stopped", 3: "back", 4: "overrunning first", 5: "overrunning"}
STEALING = {0: "none", 1: "asked", 2: "stealing", 3: "perfect steal"}
PHASES = ("between", "ready", "windup", "pitch", "live", "over")


@dataclass
class Runner:
    started_on: int
    """The base the runner started the play on; 0 is the batter."""
    char: int
    roster_loc: int
    pos: list
    velocity: list
    speed: float
    base: int
    """The last base touched: 0 for a batter still on the way to first, 4 home."""
    toward: int | None
    """The base being run to; None standing still."""
    along: float
    """Bases run, with the fraction toward the next: 1.5 is halfway from first to second."""
    frames_to_next: int
    direction: str
    stealing: str
    out: str
    forced: bool


def _runner(i: int, b: bytes) -> Runner:
    f = struct.unpack_from
    return Runner(
        started_on=i, char=f(">h", b, 0xE2)[0], roster_loc=f(">h", b, 0xE0)[0],
        pos=list(f(">3f", b, 0)), velocity=list(f(">3f", b, 0x18)), speed=f(">f", b, 0x84)[0],
        base=b[0x125], toward=b[0x127] if b[0x127] != 0xFF else None, along=f(">f", b, 0x64)[0], frames_to_next=f(">h", b, 0xEA)[0],
        direction=RUNNING.get(b[0x137], str(b[0x137])), stealing=STEALING.get(b[0x14E], str(b[0x14E])),
        out=msb.OUT_TYPE.get(b[0x12C], str(b[0x12C])), forced=bool(b[0x12D]))


_FORMATS = {"u8": "B", "s8": "b", "u16": "H", "s16": "h", "u32": "I", "s32": "i", "f32": "f"}
_SIZES = {1: "u8", 2: "u16", 4: "u32"}


class Look:
    """The game at one frame. It never changes: take another to see what happened next."""

    def __init__(self, data: bytes, frame: int, input_delay: int = 0):
        self.data, self.frame, self.input_delay = data, frame, input_delay

    def _at(self, addr: int, length: int) -> int:
        start = 0
        for base, size in BLOCKS:
            if base <= addr and addr + length <= base + size:
                return start + addr - base
            start += size
        raise BullpenError(f"{addr:#x} isn't part of a Look: read it from the emulator")

    def read_bytes(self, addr: int, length: int) -> bytes:
        at = self._at(addr, length)
        return self.data[at:at + length]

    def read(self, addr: int, size: int = 1, type: str | None = None, count: int | None = None) -> Any:
        fmt = _FORMATS[type or _SIZES[size]]
        values = struct.unpack_from(f">{count or 1}{fmt}", self.data,
                                    self._at(addr, struct.calcsize(fmt) * (count or 1)))
        return list(values) if count is not None else values[0]

    def status(self) -> dict:
        return {"frame": self.frame}

    @cached_property
    def state(self) -> msb.GameState:
        """The score, the count, the inning and where play stands."""
        return msb.read_state(self)

    @cached_property
    def phase(self) -> str:
        """What the controllers can do now: "between" (nothing: a fade, a walk-up, a replay), "ready" (pitch
        or pick off, move in the box), "windup", "pitch" (the ball is on its way), "live" (field and run)
        or "over"."""
        control = self.read(A.GameControlStateCurr)
        if control in (msb.END_OF_GAME, msb.MVP):
            return "over"
        if control == msb.LIVE_BALL:
            return "live"
        if control == msb.AT_BAT:
            return {msb.PRE_PITCH: "ready", msb.WINDUP: "windup", msb.IN_AIR: "pitch"}.get(
                self.read(A.PitcherActionState), "between")
        return "between"

    @cached_property
    def batting(self) -> int:
        """The team at bat, which is also its controller's port in a two-player game: 0 player 1's."""
        return self.read(A.BattingTeam, 4)

    @cached_property
    def ball(self) -> fielding.Ball:
        return fielding.read_ball(self)

    @cached_property
    def fielders(self) -> list[fielding.Fielder]:
        """All nine, by position (fielding.POSITIONS)."""
        return fielding.read_fielders(self)

    @cached_property
    def selected(self) -> int:
        """The fielder the fielding team's stick moves, by position; -1 none."""
        return self.read(fielding.SELECTED_FIELDER, type="s16")

    @cached_property
    def batter(self) -> batting.Batter:
        return batting.read_batter(self)

    @cached_property
    def pitch(self) -> batting.Pitch:
        """The pitcher and the pitch."""
        return batting.read_pitch(self)

    @cached_property
    def runners(self) -> list[Runner]:
        """Everyone running, the batter first; those out or home are gone."""
        out = []
        for i in range(4):
            b = self.read_bytes(msb.G_RUNNERS + i * msb.RUNNER_SIZE, msb.RUNNER_SIZE)
            if b[0xE1] != 0xFF:
                out.append(_runner(i, b))
        return out

    @cached_property
    def stars(self) -> list[int]:
        """Each team's stars."""
        return self.read(batting.TEAM_STARS, count=2)

    @cached_property
    def random(self) -> tuple[int, int]:
        """The game's two random numbers (rng.py)."""
        return tuple(self.read(fielding.G_BALL + 0x1B4C, type="s32", count=2))

    def future(self, frames: int = 360) -> list[tuple[float, float, float]]:
        """Where the game says the ball will be, each frame from now."""
        return fielding.read_future(self, frames)

    def to_dict(self) -> dict:
        """What there is to see, as plain data."""
        d = {"frame": self.frame, "phase": self.phase, "batting": self.batting, "stars": self.stars,
             **{k: v for k, v in self.state.to_dict().items() if k not in ("frame", "batting_team", "runners")},
             "batter": asdict(self.batter), "runners": [asdict(r) for r in self.runners]}
        if self.phase in ("ready", "windup", "pitch"):
            d["pitch"] = asdict(self.pitch)
        if self.phase == "live":
            d.update(ball=asdict(self.ball), fielders=[asdict(f) for f in self.fielders], selected=self.selected)
        return d

    def brief(self) -> dict:
        """What matters now, short enough to read every few frames."""
        s = self.state
        d: dict[str, Any] = {
            "frame": self.frame, "phase": self.phase, "score": [s.away_score, s.home_score],
            "inning": f"{s.half} {s.inning}", "outs": s.outs, "balls": s.balls, "strikes": s.strikes,
            "batting": self.batting, "stars": self.stars}
        if s.final_result != "NONE":
            d["result"] = s.final_result
        runners = [r for r in self.runners if r.started_on or self.phase == "live"]
        if runners:
            d["runners"] = [{"started_on": r.started_on, "bases": r.along, "going": r.direction, "pos": r.pos[::2],
                             **({"frames_to_next": r.frames_to_next} if r.direction == "forward" else {}),
                             **({"stealing": r.stealing} if r.stealing != "none" else {}),
                             **({"out": r.out} if r.out != "NONE" else {})} for r in runners]
        b, p = self.batter, self.pitch
        if self.phase in ("ready", "windup", "pitch"):
            d["batter"] = {"char": b.char, "right_handed": b.right_handed, "box_x": b.box[0], "swinging": b.swinging,
                           "charge": b.charge}
        if self.phase == "windup":
            d["pitch"] = {"windup_left": p.windup_left, "charge": p.charge_state}
        if self.phase == "pitch":
            d["pitch"] = {"kind": p.kind, "speed": p.speed, "ball": p.ball, "crosses_at_x": p.predicted_x,
                          "frames_to_batter": p.frames_to_batter,
                          "contact_frame_if_swung_now": batting.frame_if_now(p, self.input_delay)}
        if self.phase == "live":
            ball = self.ball
            who = ball.fielder_with_ball
            d["ball"] = {"state": ball.state, "result": ball.contact_result, "pos": ball.pos,
                         "lands_in": max(ball.frames_until_lands, 0),
                         **({"held_by": fielding.POSITIONS[who]} if ball.state == "HELD" and 0 <= who < 9 else {})}
            d["fielders"] = {f.position: f.pos[::2] for f in self.fielders}
            d["selected"] = fielding.POSITIONS[self.selected] if 0 <= self.selected < 9 else None
        return _rounded(d)

    def get(self, path: str) -> Any:
        """What's at a path such as "ball.pos.1", "state.outs", "runners.0.along" or "pitch.kind"."""
        value: Any = self
        for part in path.split("."):
            try:
                if part.startswith("_"):
                    raise AttributeError(part)
                value = value[part if isinstance(value, dict) else int(part)] if isinstance(
                    value, (dict, list, tuple)) else getattr(value, part)
            except IndexError:
                return None     # no such runner now, say
            except (AttributeError, KeyError, ValueError):
                raise BullpenError(f"there's no {part} to see in {path}") from None
        if callable(value):
            raise BullpenError(f"{path} isn't something to see")
        return value

    def features(self) -> list[float]:
        """The game as a fixed list of numbers, mostly from -1 to 1, for a program to learn from. FEATURES
        names them."""
        s, ball, pitch, batter = self.state, self.ball, self.pitch, self.batter
        out = [float(self.phase == p) for p in PHASES]
        out += [self.batting, s.inning / 9, s.half == "bottom", s.outs / 3, s.balls / 4, s.strikes / 3,
                (s.away_score - s.home_score) / 10, self.stars[0] / 5, self.stars[1] / 5]
        out += [batter.box[0], batter.box[2], batter.right_handed, batter.swing_frame / 30, batter.charge]
        out += [pitch.ball[0], pitch.ball[1], pitch.ball[2] / 20, pitch.predicted_x, pitch.frames_to_batter / 60,
                pitch.windup_left / 60, pitch.speed / 200]
        out += [*(v / 100 for v in ball.pos), *ball.velocity, ball.frames_until_lands / 200]
        out += [float(ball.state == name) for name in fielding.BALL_STATE.values()]
        for i, f in enumerate(self.fielders):
            out += [f.pos[0] / 100, f.pos[2] / 100, f.velocity, i == self.selected, i == ball.fielder_with_ball]
        by_start = {r.started_on: r for r in self.runners}
        for i in range(4):
            r = by_start.get(i)
            out += [1, r.pos[0] / 100, r.pos[2] / 100, r.along / 4, r.speed] if r else [0] * 5
        # The game leaves values from other plays and modes lying in what it isn't using
        return [max(-10.0, min(10.0, float(v))) if v == v else 0.0 for v in out]


FEATURES: list[str] = (
    [f"phase {p}" for p in PHASES]
    + ["batting team", "inning", "bottom", "outs", "balls", "strikes", "away lead", "stars 0", "stars 1"]
    + ["box x", "box z", "right-handed", "swing frame", "charge"]
    + ["pitch x", "pitch y", "pitch z", "pitch x at the batter", "frames to the batter", "windup left", "pitch speed"]
    + ["ball x", "ball y", "ball z", "ball vx", "ball vy", "ball vz", "ball lands in"]
    + [f"ball {s.lower()}" for s in fielding.BALL_STATE.values()]
    + [f"{p} {v}" for p in fielding.POSITIONS for v in ("x", "z", "speed", "selected", "has the ball")]
    + [f"runner {i} {v}" for i in range(4) for v in ("there", "x", "z", "bases", "speed")])


def _rounded(v: Any) -> Any:
    if isinstance(v, float):
        return round(v, 2) if v == v else None
    if isinstance(v, dict):
        return {k: _rounded(x) for k, x in v.items()}
    return [_rounded(x) for x in v] if isinstance(v, (list, tuple)) else v


_COMPARE: dict[str, Callable[[Any, Any], bool]] = {
    "==": operator.eq, "!=": operator.ne, "<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge,
    "in": lambda a, b: a in b}


def when(conditions: list[dict], mode: str = "all") -> Callable[[Look], bool]:
    """A test of a Look, from data: [{"see": "ball.state", "op": "==", "value": "HELD"}, ...]. mode: "all" of
    them or "any". Something that isn't there to compare (no such runner) makes its condition false."""
    if mode not in ("all", "any"):
        raise BullpenError(f"mode is all or any, not {mode}")
    tests = []
    for c in conditions:
        if set(c) - {"see", "op", "value"} or not {"see", "value"} <= set(c):
            raise BullpenError(f'a condition is {{"see": ..., "op": ..., "value": ...}}, not {c}')
        if c.get("op", "==") not in _COMPARE:
            raise BullpenError(f"op is one of {' '.join(_COMPARE)}, not {c['op']}")
        tests.append((c["see"], _COMPARE[c.get("op", "==")], c["value"]))

    def holds(now: Look, path: str, compare: Callable[[Any, Any], bool], value: Any) -> bool:
        seen = now.get(path)
        try:
            return (seen is not None or value is None) and bool(compare(seen, value))
        except TypeError:
            raise BullpenError(f"can't compare {path}, which is {seen!r}, with {value!r}") from None
    return lambda now: (all if mode == "all" else any)(holds(now, *t) for t in tests)


def look(pen: Bullpen) -> Look:
    """The game as it is now."""
    return Look(b"".join(pen.read_bytes(a, n) for a, n in BLOCKS), pen.status()["frame"], pen.input_delay)


def step(pen: Bullpen, frames: int = 1, pads: dict[int, dict | None] | None = None, **run: Any) -> Look:
    """Set the controllers (Bullpen.step's pads), run, and look. until= stops it early, as for pen.run."""
    r = pen.step(frames, pads=pads, read=BLOCKS, **run)
    return Look(r["data"], r["frame"], pen.input_delay)


def watch(pen: Bullpen, frames: int, every: int = 1, pads: dict[int, dict | None] | None = None,
          **run: Any) -> list[Look]:
    """Run, looking at every frame (or every nth), in one round trip."""
    r = pen.step(frames, pads=pads, read=BLOCKS, every=every, **run)
    first = r["frame"] - r["frames_run"]
    return [Look(s, first + (i + 1) * every, pen.input_delay) for i, s in enumerate(r["samples"])]
