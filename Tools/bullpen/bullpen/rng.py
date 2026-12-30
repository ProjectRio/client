"""The game's luck: read it, foresee it, set it, or decide it.

A match has two random numbers from 0 to 32767 (g_Ball.StaticRandomInt1 and 2; mssb-dtk game_math.c and
ball_physics.c). Every frame steps both by a fixed rule, before anything else happens. What needs luck takes the
remainder of the first: a hit's direction, height and power all come from that one number, on the frame of contact.
RandomInt_Game, which the CPU's choices, star pitches and wild bounces draw from, also stirs the first.

So nothing is random: the same frame of the same game always has the same luck, and waiting a frame changes it. A
movie or a search relies on that. To try the same inputs under other luck, seed() the game first.

    write(pen, 1234, 5678)                  the two numbers, as they are now
    with held(pen, 0, 0): ...               every frame has these
    with forced(pen, {"star": 1}): ...      what a function draws (see sites)
"""

from __future__ import annotations

import bisect
import re
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from typing import Iterator

from . import symbols
from .client import Bullpen, BullpenError
from .fielding import G_BALL

NUMBERS = G_BALL + 0x1B4C       # g_Ball.StaticRandomInt1, StaticRandomInt2: s32 each
FRAMES_AT_PLAY = G_BALL + 0x1B64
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
        one = ((one << 3) + (one >> 1) + (one & 0x505)) & 0x7FFF
        two = ((two << 3) + (two >> 2) + (two & 0x505)) & 0x7FFF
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
