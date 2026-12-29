"""The game's luck: read it, foresee it, set it, or decide it.

Everything random about a hit or a CPU player comes from two seeds in g_Ball and a frame count
(mssb-dtk src/game/ball/ball_physics.c and src/game/math/game_math.c). The stat file records the
three at contact as RNG1, RNG2 and RNG3:

- s1 (StaticRandomInt1) and s2 (StaticRandomInt2), 15 bits each. Every simulated frame starts by
  stepping both through a fixed map (UpdateRandomInts). Nothing outside goes in.
- at_play (totalFramesAtPlay), the frames since the pitch was set up. It goes into every draw.

Two other things change the seeds:

- A draw (RandomInt_Game) changes s1, never s2. The CPU pitcher and CPU batter draw at a few set
  moments of a pitch. A human pitcher and batter draw nothing before contact, except for some
  captain star pitches.
- A reseed (setDefaultInMemBall) mixes both seeds with two frame counts. It happens once as each
  pitch is set up, and closing the pause menu sets the pitch up again. So a pause is a new roll.

The C library's rand() is a different generator. In a match it seeds these two once, as the game
loads, and after that it only drives effects and stadium objects. Dust from sprinting calls
rand(), so it doesn't move a hit.

Because the maps are not one to one, values die out: the longer the seeds step without a draw,
the fewer values they can hold (settled()), until each is in one of a few cycles.

So nothing is random: the same frame of the same game always has the same luck, and waiting a frame
changes it. A movie or a search relies on that. To try the same inputs under other luck, seed() the
game first.

    read_rng(pen).step(30).values           RNG1-3 so many frames on, if nothing draws
    write(pen, 1234, 5678)                  the two seeds, as they are now
    with held(pen, 0, 0): ...               every frame has these
    with forced(pen, {"star": 1}): ...      what a function draws (see sites)
"""

from __future__ import annotations

import bisect
import re
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from typing import Callable, Iterator

from . import symbols
from .client import Bullpen, BullpenError
from .fielding import G_BALL

S1, S2, AT_PLAY = 0x80892684, 0x80892688, 0x8089269C   # g_Ball + 0x1B4C, 0x1B50, 0x1B64
FRAME_COUNT = 0x807B1828    # FrameCountOfEntireGame.frameCount: simulated frames, u32
MENU_FRAMES = 0x800E8700    # g_d_GameSettings.FrameCountWhileNotAtMainMenu, u16
CONTACT_RNG = 0x802EC010    # u16[3]: the client's record of the three values at contact

SEEDS = 0x8000
MASK = SEEDS - 1


def step1(s: int) -> int:
    return ((s << 3) + (s >> 1) + (s & 0x505)) & MASK


def step2(s: int) -> int:
    return ((s << 3) + (s >> 2) + (s & 0x505)) & MASK


def remainder(a: int, n: int) -> int:
    """C's a % n: the sign follows a."""
    r = abs(a) % abs(n)
    return -r if a < 0 else r


def draw_offset(s2: int, at_play: int, limit: int) -> int:
    """What a draw below `limit` adds to s1."""
    return s2 // limit - (s2 & 0xFF) + at_play


@dataclass(frozen=True)
class Rng:
    """The random state on one frame. frame_count and menu_frames only matter to a reseed."""
    s1: int
    s2: int
    at_play: int
    frame_count: int = 0
    menu_frames: int = 0

    @property
    def values(self) -> tuple[int, int, int]:
        """RNG1, RNG2, RNG3, as a stat file has them and pyrio.sim takes them."""
        return self.s1, self.s2, self.at_play

    def step(self, frames: int = 1) -> Rng:
        """The state `frames` frames on, if nothing draws and no pitch is set up."""
        s1, s2 = self.s1, self.s2
        for _ in range(frames):
            s1, s2 = step1(s1), step2(s2)
        return Rng(s1, s2, min(self.at_play + frames, 0x7FFF), self.frame_count + frames,
                   (self.menu_frames + frames) & 0xFFFF)

    def draw(self, limit: int) -> tuple[int, Rng]:
        """RandomInt_Game(limit): a number from 0 up to limit, and the state after it."""
        if abs(limit) <= 1:
            return 0, self
        s1 = self.s1 + draw_offset(self.s2, self.at_play, abs(limit))
        value = abs(s1) % abs(limit)
        return (-value if limit < 0 else value), replace(self, s1=s1)

    def reseed(self) -> Rng:
        """setDefaultInMemBall, on this frame: a new pitch is set up."""
        turn = self.frame_count % 10 + 1
        s1 = ((self.s2 << 4) + turn * self.s2 * self.s1 + (self.frame_count >> 1)
              + self.menu_frames) & MASK
        s2 = ((s1 << 3) + turn * self.s2 * (self.s2 + 1) + (self.frame_count >> 1)
              + (self.menu_frames >> 1)) & MASK
        return replace(self, s1=s1, s2=s2, at_play=0)

    def next_pitch(self, frames: int) -> Rng:
        """The state as the next pitch is set up, `frames` frames on, if nothing draws until then
        (true while the game is paused)."""
        return self.step(frames).reseed()

    def to_dict(self) -> dict:
        return asdict(self)


def read_rng(pen: Bullpen) -> Rng:
    raw = pen.read_bytes(S1, AT_PLAY + 2 - S1)
    word = lambda o, n: int.from_bytes(raw[o:o + n], "big", signed=True)  # noqa: E731
    return Rng(word(0, 4), word(4, 4), word(AT_PLAY - S1, 2), pen.read(FRAME_COUNT, 4),
               pen.read(MENU_FRAMES, 2))


# ---- Which values can come up ----

@lru_cache(maxsize=None)
def _table(which: int) -> list[int]:
    return [{1: step1, 2: step2}[which](s) for s in range(SEEDS)]


@lru_cache(maxsize=None)
def settled(which: int, frames: int) -> frozenset[int]:
    """Every value seed 1 or 2 can hold after stepping `frames` frames or more without a draw or a
    reseed, whatever it started as."""
    after_step = _table(which)
    values = frozenset(range(SEEDS))
    for _ in range(frames):
        after = frozenset(map(after_step.__getitem__, values))
        if len(after) == len(values):   # only cycles are left
            break
        values = after
    return values


def cycle(which: int, start: int) -> tuple[int, tuple[int, ...]]:
    """(frames before `start` reaches its cycle, the cycle's values in order)."""
    step = {1: step1, 2: step2}[which]
    seen: dict[int, int] = {}
    path: list[int] = []
    s = start
    while s not in seen:
        seen[s] = len(path)
        path.append(s)
        s = step(s)
    return seen[s], tuple(path[seen[s]:])


def frames_until(start: Rng, wanted: Callable[[Rng], bool], limit: int = 2000) -> int | None:
    """The first frame from `start` on which `wanted` holds, if nothing draws, or None."""
    state = start
    for n in range(limit + 1):
        if wanted(state):
            return n
        state = state.step()
    return None


@lru_cache(maxsize=64)
def _offsets(limit: int, at_play: int, frames: int) -> tuple[tuple[int, int], ...]:
    """(draw offset, how many of the settled s2 values give it), for one draw below limit."""
    return tuple(sorted(Counter(draw_offset(s, at_play, limit)
                                for s in settled(2, frames)).items()))


# ---- Setting them

NUMBERS = G_BALL + 0x1B4C       # g_Ball.StaticRandomInt1, StaticRandomInt2: s32 each
_BLR = 0x4E800020


def read(pen: Bullpen) -> tuple[int, int]:
    one, two = pen.read(NUMBERS, type="s32", count=2)
    return one, two


def write(pen: Bullpen, one: int, two: int) -> None:
    """Set them. The next frame steps them before using them: what it uses is advance(one, two)."""
    for i, v in enumerate((one, two)):
        if not 0 <= v <= 0x7FFF:
            raise BullpenError("the game's random numbers go from 0 to 32767")
        pen.write(NUMBERS + 4 * i, v, 4)


def seed(pen: Bullpen, n: int) -> tuple[int, int]:
    """Give the game its nth luck, the same one for the same n. 0 to 32767 are all different."""
    one, two = (n * 12347 + 101) & 0x7FFF, (n * 5417 + (n >> 15) * 4099 + 7919) & 0x7FFF
    write(pen, one, two)
    return one, two


def advance(one: int, two: int, frames: int = 1) -> tuple[int, int]:
    """The two numbers so many frames on, if nothing draws from them (UpdateRandomInts)."""
    for _ in range(frames):
        one, two = step1(one), step2(two)
    return one, two


@lru_cache(maxsize=1)
def _earlier() -> tuple[dict[int, list[int]], dict[int, list[int]]]:
    first: dict[int, list[int]] = {}
    second: dict[int, list[int]] = {}
    for v in range(0x8000):
        one, two = advance(v, v)
        first.setdefault(one, []).append(v)
        second.setdefault(two, []).append(v)
    return first, second


def before(one: int) -> list[int]:
    """What to set the first number to for the next frame to use this one. Some can't be reached: []."""
    return _earlier()[0].get(one, [])


def draw(one: int, two: int, frames_at_play: int, below: int) -> tuple[int, int]:
    """RandomInt_Game(below) in a match: what it gives, and the first number after it."""
    if below <= 1:
        return 0, one
    one = one - (two & 0xFF) + two // below + frames_at_play
    return abs(one) % below, one    # C's remainder keeps the sign, which the game then drops


@contextmanager
def held(pen: Bullpen, one: int, two: int) -> Iterator[None]:
    """Every frame starts with these two numbers, for as long as this lasts."""
    write(pen, one, two)
    start = _function(pen, "UpdateRandomInts")
    code = [0x3C600000 | (NUMBERS + 0x8000) >> 16, 0x38630000 | NUMBERS & 0xFFFF,   # r3 = NUMBERS
            0x38000000 | one, 0x90030000, 0x38000000 | two, 0x90030004, _BLR]
    was = pen.read(start, 4, count=len(code))
    for i, instruction in enumerate(code):
        pen.write_code(start + 4 * i, instruction)
    try:
        yield
    finally:
        for i, instruction in enumerate(was):
            pen.write_code(start + 4 * i, instruction)


# ---- Deciding what a draw gives

@dataclass(frozen=True)
class Site:
    """A call in the game that draws a random number."""
    name: str
    """The function it's in, with #2, #3... for its later ones."""
    addr: int
    ranged: bool
    """RandomInt_Game_Range(low, high), and not RandomInt_Game(below), which gives 0 to below - 1."""


def _function(pen: Bullpen, name: str) -> int:
    for hit in symbols.lookup(name, pen=pen):
        if hit["name"] == name and hit["module"] == "game" and hit["addr"]:
            return int(hit["addr"], 16)
    raise BullpenError(f"can't find {name}: is a game loaded, and mssb-dtk there (BULLPEN_DTK)?")


@lru_cache(maxsize=1)
def _functions() -> tuple[list[int], list[str]]:
    """The game REL's functions by where they start in .text."""
    found = []
    for module, path in symbols._files():
        if module == "game":
            for name, start in re.findall(r"^(\S+) = \.text:0x([0-9A-Fa-f]+);.*type:function", path.read_text(), re.M):
                found.append((int(start, 16), name))
    found.sort()
    return [f[0] for f in found], [f[1] for f in found]


def sites(pen: Bullpen) -> list[Site]:
    """Every call that draws a number, in the game's code as it's loaded."""
    text = symbols.rel_sections(pen).get("game", {}).get(".text")
    if text is None:
        raise BullpenError("no match is loaded")
    targets = {_function(pen, "RandomInt_Game"): False, _function(pen, "RandomInt_Game_Range"): True}
    starts, names = _functions()
    length = starts[-1] & ~3
    code = b"".join(pen.read_bytes(text + at, min(0x100000, length - at)) for at in range(0, length, 0x100000))
    out: list[Site] = []
    seen: dict[str, int] = {}
    for at in range(0, length, 4):
        if code[at] & 0xFC != 0x48 or code[at + 3] & 3 != 1:   # bl
            continue
        offset = int.from_bytes(code[at:at + 4], "big") & 0x03FFFFFC
        target = text + at + offset - (0x04000000 if offset & 0x02000000 else 0)
        if target not in targets:
            continue
        name = names[bisect.bisect_right(starts, at) - 1]
        seen[name] = seen.get(name, 0) + 1
        out.append(Site(name if seen[name] == 1 else f"{name}#{seen[name]}", text + at, targets[target]))
    return out


@contextmanager
def forced(pen: Bullpen, results: dict[str, int]) -> Iterator[list[Site]]:
    """While this is on, these draws give these numbers. Each is named by its function, as sites() lists
    them: "name" is all of that function's, "name#2" only its second ("name#1" its first)."""
    known = sites(pen)
    changes: dict[int, int] = {}
    for name, value in results.items():
        function, _, nth = name.partition("#")
        hits = [s for s in known if s.name.partition("#")[0] == function and (
            not nth or (s.name.partition("#")[2] or "1") == nth)]
        if not hits:
            close = sorted({s.name for s in known if function.lower() in s.name.lower()})
            raise BullpenError(f"nothing called {name} draws a random number" +
                               (f"; there's {', '.join(close)}" if close else ""))
        if not -0x8000 <= value <= 0x7FFF:
            raise BullpenError(f"{name}: {value} is too big to give")
        changes.update({s.addr: value for s in hits})
    was = {addr: pen.read(addr, 4) for addr in changes}
    for addr, value in changes.items():
        pen.write_code(addr, 0x38600000 | value & 0xFFFF)   # li r3, value, in place of the call
    try:
        yield [s for s in known if s.addr in changes]
    finally:
        for addr, instruction in was.items():
            pen.write_code(addr, instruction)
