"""The match's random numbers: read them, step them, and say which values can ever come up.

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
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from .client import Bullpen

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
