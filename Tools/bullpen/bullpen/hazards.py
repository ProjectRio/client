"""Aims a real hit at a stadium hazard, all worked out before the game starts.

plan() picks a batter, a swing, where to stand and the random numbers that send the ball into a
hazard, by making every hit with pyrio.sim and flying it. play() boots that at-bat, makes the swing
and says how the real ball compares. The hit is an ordinary one: nothing overrides its angles or
power. Only the luck is chosen, and only from numbers a real game can have (rng.settled).

    python -m bullpen.hazards list
    python -m bullpen.hazards who plant-0               which characters can do it, and how
    python -m bullpen.hazards plan tornado-1 --batter Yoshi
    python -m bullpen.hazards play mystery-3 note-0 cannon-1

Two kinds of luck decide the play:

- The hit's: g_Ball's two seeds and the frames at play (rng.py), set here at the release.
- The hazards': one 15-bit number, stadiumObjectCollision.rngState (mssb-dtk stadium_framework.c).
  Between pitches the game rolls it afresh every frame, and once the pitch is set up nothing outside
  goes in: each draw steps it by x * 5 + 1. So that number at contact, with the order hazards draw
  in, decides every plant, tornado, barrel and Thwomp of the play. Luck is that generator.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import struct
import tempfile
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

from pyrio import Character, Hand, PitchType, Stadium, SwingType
from pyrio.geometry import _files as park_files
from pyrio.sim import HitInputs, HitResult, simulate_hit
from pyrio.sim import _live_ball as live

from . import batting, hits, hud, msb, rng
from .batting import Forecast
from .client import Bullpen, BullpenError
from .hits import Choice
from .rng import Rng

COLLISION = 0x808961C4                  # stadiumObjectCollision
RNG_STATE = COLLISION + 0x66            # s16
OBJECT_SIZE = 0xE8
KINDS = ("piranha", "block", "tornado", "cannon")
Vec = tuple[float, float, float]


# ---- The hazards' luck ----

_FIFTH = pow(5, -1, 32768)


class Luck:
    """stadium_framework.c rng(): the hazards' own generator. Also stands in for the random.Random
    pyrio's hazards draw from, so they roll what the game does."""

    def __init__(self, state: int) -> None:
        self.state = state
        self.draws: list[tuple[int, int]] = []

    def back(self, draws: int) -> Luck:
        """The generator so many draws ago. Bowser Castle's six Thwomps draw their fall speeds just
        before the pitch is set up, so theirs are the last six before contact."""
        state = self.state
        for _ in range(draws):
            state = (state - 1) * _FIFTH % 32768
        return Luck(state)

    def below(self, limit: int) -> int:
        self.state = (self.state * 5 + 1) % 32768
        self.draws.append((limit, self.state % limit))
        return self.state % limit

    # What pyrio's _Tornado asks for: its spin, then its heading
    def choice(self, options: Sequence[Any]) -> Any:
        return options[self.below(len(options))]

    def random(self) -> float:
        return self.below(1000) / 1000.0

    def randrange(self, limit: int) -> int:
        return self.below(limit)


# ---- Targets ----

@dataclass(frozen=True)
class Target:
    id: str
    kind: str
    stadium: Stadium
    at: Vec
    """The point to aim for: a block's middle, the middle of a tornado's catch, a plant's mouth.
    For a cannon, its own place: the barrel's path depends on the hit."""

    @property
    def bearing(self) -> float:
        """Degrees from straight away, positive toward x > 0."""
        return math.degrees(math.atan2(self.at[0], self.at[2]))


BLOCK_HEIGHT = 4.0
PLANT_SCALE = 1.2857142857
MOUTH = 4.3


@lru_cache(maxsize=None)
def _sheet(stadium: Stadium) -> dict[str, Any]:
    """pyrio's data on a park, read once. The loader's name changed in pyrio 1.2."""
    load = getattr(park_files, "shared_park_sheet", None) or park_files.park_sheet
    return load(stadium)


@lru_cache(maxsize=1)
def targets() -> dict[str, Target]:
    out = {}
    for stadium in Stadium:
        for h in _sheet(stadium)["hazards"]:
            if h["kind"] not in KINDS:
                continue
            x, y, z = h["pos"]
            up = {"block": BLOCK_HEIGHT / 2, "tornado": 0.75, "piranha": MOUTH - y}.get(h["kind"], 0)
            out[h["id"]] = Target(h["id"], h["kind"], stadium, (x, y + up, z))
    return out


# ---- What is known before the game starts ----

@lru_cache(maxsize=1)
def _plate() -> dict[str, Any]:
    return json.loads(Path(__file__).with_name("plate.json").read_text())


def at_the_plate(batter: Character, pitcher: Character, stadium: Stadium, numbers: Rng) -> Forecast:
    """The contact of this pitcher's plain pitch to this batter, whose A has been held since the
    windup for a charge. numbers: the hit's luck at the release."""
    plate, who = _plate(), _plate()["batters"][batter.label]
    path = plate["pitchers"][pitcher.label]
    z = who["z"]
    n = next(i for i, p in enumerate(path) if p[3] <= z)
    ball, old = path[n], path[n - 3]            # calculateIfHitBall: x is taken this way, bug and all
    x = (ball[1] - old[1]) * (ball[3] - z) / (ball[3] - old[3]) + old[1]
    frames = ball[0]
    hand = batter.attributes.batting_stance
    sign = 1 if hand is Hand.RIGHT else -1
    at_bat = HitInputs(batter=batter, pitcher=pitcher, pitch_type=PitchType.CURVE,
                       swing=SwingType.SLAP, batting_hand=hand, batter_x=0.0, ball_x=sign * x,
                       ball_z=z, stadium=stadium)
    charged = plate["windup"] + frames - batting.FRAMES_TO_CHARGE + 1
    return Forecast(at_bat=at_bat, rng=numbers.step(frames), frames=frames, box_x=0.0,
                    walk_frames=max(0, frames - 11), kinds=("slap", "charge"),
                    charges=batting.charges_by_frame(charged, who["full"], who["down"]))


# ---- The barrel (sta_c5.c) ----

@dataclass(frozen=True)
class Barrel:
    cannon: str
    fired: int
    """Frames after contact."""
    path: tuple[Vec, ...]
    """Where it is on each frame from then on."""


def _cannons() -> list[dict[str, Any]]:
    return [h for h in _sheet(Stadium.DK_JUNGLE)["hazards"] if h["kind"] == "cannon"]


def barrel_path(cannon: dict[str, Any], x: float, z: float, frames: int = 237) -> tuple[Vec, ...]:
    """dkBarrelSetPath and dkBarrelAdvanceMotion: a curve from the cannon, bent through (x, z) and
    out to that side, bouncing."""
    cx, _, cz = cannon["pos"]
    side = math.copysign(80, x - cx) if x != cx else -math.copysign(80, cx)
    away = math.hypot(x - cx, z - cz)
    points = [(cx + 10 * (x - cx) / away, cz + 10 * (z - cz) / away),
              (cx + (x - cx) / 3, cz + (z - cz) / 3), (cx + (x - cx) * 2 / 3, cz + (z - cz) * 2 / 3),
              (x, z), (x + (side - x) / 3, z), (x + 2 * (side - x) / 3, z), (side, z)]
    y, up, out = 16.5, 0.7, [(points[0][0], 16.5, points[0][1])]
    for frame in range(frames):
        t = 0.0042 * frame
        basis = [math.comb(6, i) * t ** i * (1 - t) ** (6 - i) for i in range(7)]
        y += up     # SCALE_TO_FRAME(0.7), then 0.044 less each frame
        if y < 0:
            y, up = 0.0, -0.5 * up
        up -= 0.044
        out.append((sum(b * p[0] for b, p in zip(basis, points)), y,
                    sum(b * p[1] for b, p in zip(basis, points))))
    return tuple(out)


def barrel_for(landing: Vec, path: Sequence[Vec], luck: Luck) -> Barrel | None:
    """The barrel this hit sets off, if the roll allows one: dkCannonUpdateFiring as the ball is hit."""
    if luck.below(100) + 1 > 63:
        return None
    lx, _, lz = landing
    away = math.hypot(lx, lz)
    angle = math.degrees(math.acos(lz / away))
    cannons = _cannons()
    which = (luck.below(100) // 50) if angle < 18 else (0 if lx < 0 else 1)
    if away > 90 * (1 - angle / 45) + 73 * angle / 45:
        return None
    for frame, (x, y, z) in enumerate(path[1:], 1):
        if away > 52:
            if y >= path[frame - 1][1]:
                continue
            scale = min(68.0, max(52.0, away)) / away
            aim = lx * scale, lz * scale
        else:
            if math.hypot(x, z) <= 52:
                continue
            aim = x, max(z, 45.0)
        return Barrel(cannons[which]["id"], frame, barrel_path(cannons[which], *aim))
    return None


_JAW: dict[str, tuple[tuple[float, float], ...]] = {
    "pop": (
        (-4.498, -0.009), (-4.498, 0.008), (-4.497, 0.054), (-4.493, 0.124), (-4.486, 0.209), (-4.474, 0.304),
        (-4.458, 0.402), (-4.438, 0.495), (-4.419, 0.578), (-4.402, 0.644), (-4.392, 0.689), (-4.391, 0.705),
        (-4.402, 0.687), (-4.425, 0.627), (-4.453, 0.525), (-4.475, 0.389), (-4.481, 0.226), (-4.463, 0.047),
    ),
    "sway": (
        (-4.17, -0.265), (-4.174, -0.255), (-4.186, -0.232), (-4.203, -0.201), (-4.221, -0.17),
        (-4.24, -0.146), (-4.256, -0.137), (-4.268, -0.149), (-4.274, -0.19), (-4.272, -0.268),
        (-4.267, -0.318), (-4.258, -0.38), (-4.247, -0.454), (-4.231, -0.537), (-4.211, -0.628),
        (-4.187, -0.725), (-4.158, -0.826), (-4.124, -0.93), (-4.086, -1.035), (-4.045, -1.139), (-4, -1.241),
        (-3.952, -1.339), (-3.903, -1.432), (-3.854, -1.519), (-3.805, -1.598), (-3.759, -1.67),
        (-3.716, -1.732), (-3.677, -1.784), (-3.645, -1.825), (-3.621, -1.855), (-3.605, -1.872),
        (-3.597, -1.878), (-3.597, -1.872), (-3.605, -1.857), (-3.62, -1.832), (-3.641, -1.799),
        (-3.667, -1.759), (-3.696, -1.712),
    ),
    "low": (
        (-4.17, -0.265), (-4.218, 0.021), (-4.218, 0.618), (-4.119, 1.102), (-4.138, 1.076), (-4.249, 0.677),
        (-4.304, 0.005), (-4.162, -0.81), (-3.771, -1.592), (-3.211, -2.19), (-2.648, -2.548),
        (-2.262, -2.716), (-2.101, -2.799), (-2.096, -2.857), (-2.214, -2.886), (-2.422, -2.872),
        (-2.679, -2.804), (-2.942, -2.686), (-3.174, -2.538), (-3.45, -2.29), (-3.746, -1.915),
        (-3.986, -1.454), (-4.127, -0.974), (-4.174, -0.554), (-4.17, -0.265), (-4.159, -0.123),
        (-4.155, -0.083), (-4.158, -0.111), (-4.164, -0.174), (-4.168, -0.236),
    ),
    "high": (
        (-4.17, -0.265), (-4.209, -0.026), (-4.216, 0.471), (-4.157, 0.924), (-4.138, 1.076), (-4.212, 0.906),
        (-4.311, 0.601), (-4.381, 0.174), (-4.392, -0.297), (-4.326, -0.75), (-4.22, -1.123), (-4.12, -1.377),
        (-4.057, -1.51), (-4.026, -1.575), (-4.019, -1.594), (-4.032, -1.574), (-4.058, -1.526),
        (-4.09, -1.457), (-4.12, -1.373), (-4.158, -1.243), (-4.197, -1.051), (-4.218, -0.821),
        (-4.216, -0.594), (-4.195, -0.4), (-4.17, -0.265), (-4.155, -0.205), (-4.151, -0.188),
        (-4.153, -0.198), (-4.16, -0.225), (-4.167, -0.251),
    ),
}
"""A plant's head joint (down, toward its back) by the frame of each animation, read out of the game."""


class _Plant(live._Hazard):
    """parkPlant_update (sta_c3.c) with the bite as the game does it. pyrio's plant catches any ball
    that comes near enough to snap at; the game's has to get its mouth to it."""

    def __init__(self, spec: dict[str, Any], sheet: dict[str, Any], play: live._LiveBall) -> None:
        super().__init__(spec, sheet, play)
        self.state = "idle"
        self.timer = 0
        self.scale = 0.2
        self.anim, self.at, self.speed = "pop", 0.0, 1.0
        self.star = False
        self.turn = 0.0

    def head(self) -> tuple[float, float]:
        # The game poses the plant, then moves the animation on, so the head is a step behind it
        table = _JAW[self.anim]
        n, part = divmod(min(max(self.at - self.speed, 0.0), len(table) - 1), 1)
        (a, b), (c, d) = table[int(n)], table[min(int(n) + 1, len(table) - 1)]
        return a + part * (c - a), b + part * (d - b)

    def mouth(self) -> Vec:
        down, back = self.head()
        x, _, z = self.location
        back *= self.scale
        return (x + back * math.sin(self.turn), -(1.2 * self.scale + self.scale * down),
                z + back * math.cos(self.turn))

    def update(self, ball: live._Ball) -> None:
        luck: Luck = self.play.rng      # type: ignore[assignment]
        dx, dz = ball.location[0] - self.location[0], ball.location[2] - self.location[2]
        near = math.hypot(dx, dz)
        s = self.spec
        if self.state == "idle":
            if near <= s["popDist"] and ball.location[1] <= s["popMaxY"] and not ball.holder:
                self.star = luck.below(100) >= 70
                luck.below(3)
                self.state, self.timer = "up", s["popFrames"]
                self.play.record(live.LiveBallEventKind.HAZARD, hazard=self.id, hazard_kind=self.kind,
                                 result="pop", is_star_plant=self.star)
                self.at = 1.0
            return
        if self.state == "hold":
            self._hold(ball)
            return
        if self.state != "up":
            return
        if self.timer > 0:
            self.timer -= 1
            self.scale += (s["scale"] - 0.2) / s["popFrames"]
        if not self.star and not ball.holder:
            snapping = self.anim in ("low", "high")
            if not snapping and near < 5.5 * self.scale and (
                    1.5 * self.scale <= ball.location[1] <= 8.5 * self.scale):
                # The bite this frame is still from where the head was
                if self._bites(ball):
                    luck.below(3)
                    self._catch(ball, luck)
                    return
                self.anim = "low" if ball.location[1] < 5.0 * self.scale else "high"
                self.speed = (0.8, 1.0, 1.2)[luck.below(3)]
                self.at = 0.0
            elif snapping:
                if self._bites(ball):
                    self._catch(ball, luck)
                    return
            else:
                self.turn = math.atan2(-dx, -dz)
        self.at += self.speed
        if self.at > len(_JAW[self.anim]):
            self.anim, self.at, self.speed = "sway", 1.0, 1.0

    def _bites(self, ball: live._Ball) -> bool:
        a, b = tuple(ball.previous), tuple(ball.location)
        return _segment(a, b, self.mouth()) <= self.spec["catchRadius"] * self.scale    # type: ignore[arg-type]

    def _catch(self, ball: live._Ball, luck: Luck) -> None:
        s = self.spec
        self.heading = math.radians((s["spitBase"] + luck.below(int(10 * s["spitRange"])) / 10.0) % 360)
        self.state, self.timer = "hold", s["turnFrames"] + s["spitFrame"]
        ball.capture(self)
        ball.velocity = [0.0, 0.0, 0.0]
        self.play.record(live.LiveBallEventKind.CAPTURE, hazard=self.id, hazard_kind=self.kind,
                         heading_deg=math.degrees(self.heading))

    def _hold(self, ball: live._Ball) -> None:
        s = self.spec
        ball.location[:] = [self.location[0], 4.5 * self.scale, self.location[2]]
        self.timer -= 1
        if self.timer <= 0:
            out = math.sin(self.heading), -math.cos(self.heading)
            ball.location[:] = [self.location[0] + 5 * self.scale * out[0], 2.0 * self.scale,
                                self.location[2] + 5 * self.scale * out[1]]
            ball.release((s["spitSpeed"] * out[0], 0.0, s["spitSpeed"] * out[1]))
            self.state = "spent"
            self.play.record(live.LiveBallEventKind.RELEASE, hazard=self.id, hazard_kind=self.kind)


class _Rolling(live._Hazard):
    """The barrel as something the ball can hit. pyrio has the cannon but not this."""

    def __init__(self, barrel: Barrel, play: live._LiveBall) -> None:
        self.barrel = barrel
        self.triangles = None
        start = barrel.path[0]
        super().__init__({"id": barrel.cannon, "kind": "cannon", "mesh": "barrel", "pos": start},
                         _sheet(Stadium.DK_JUNGLE), play)
        self.triangles = None

    def update(self, ball: live._Ball) -> None:
        # The game tests the ball before it moves the barrel on
        n = self.play.frame - self.barrel.fired - 1
        if not 1 <= n < len(self.barrel.path):
            self.triangles = None
            return
        (x, _, z), (px, _, pz) = self.barrel.path[n], self.barrel.path[n - 1]
        if (x, z) != (px, pz):
            turn = math.degrees(math.acos(max(-1.0, min(1.0, (pz - z) / math.hypot(x - px, z - pz)))))
            self.spec["yaw"] = -(360 - turn if x < px else turn)
        self.location = list(self.barrel.path[n])
        self.rebuild()


# ---- Flying the ball ----

def _single(x: float) -> float:
    return struct.unpack(">f", struct.pack(">f", x))[0]


_GRAVITY = _single(0.00275)
_KEPT = _single(1 - _single(_single(40) / _single(10000)))


def step(ball: Vec, velocity: Vec, push: Vec) -> tuple[Vec, Vec]:
    """One frame of a ball touching nothing (ball_physics.c liveBallHitPhysics), in the game's own
    32-bit numbers and order: gravity, air, the hit's steady push, then the move. From what the game
    holds on any frame it gives the next one to the last bit."""
    x, y, z = velocity
    x, y, z = (_single(v * _KEPT) for v in (x, _single(y - _GRAVITY), z))
    moved = (_single(x + push[0]), _single(y + push[1]), _single(z + push[2]))
    return (_single(ball[0] + moved[0]), _single(ball[1] + moved[1]), _single(ball[2] + moved[2])), moved


def flight(hit: HitResult) -> tuple[Vec, ...]:
    """The hit through the air to its landing and a frame more. Not pyrio's own trajectory, which
    starts every hit at the character's pitching height without the size multiplier the game puts on
    it (batter.c initializes boxPosition.y so), up to 0.4 m low."""
    x, _, z = hit.trajectory[0]
    ball: Vec = (_single(x), _single(_plate()["batters"][hit.inputs.batter.label]["y"]), _single(z))
    velocity: Vec = tuple(map(_single, hit.velocity))       # type: ignore[assignment]
    push: Vec = tuple(map(_single, hit.acceleration))       # type: ignore[assignment]
    out = [ball]
    while ball[1] > 0 and len(out) < 1200:
        ball, velocity = step(ball, velocity, push)
        out.append(ball)
    out.append(step(ball, velocity, push)[0])
    return tuple(out)


def lands(path: Sequence[Vec]) -> Vec:
    """Where a flight comes down."""
    a, b = path[-3], path[-2]
    t = a[1] / (a[1] - b[1]) if a[1] != b[1] else 0.0
    return a[0] + t * (b[0] - a[0]), 0.0, a[2] + t * (b[2] - a[2])


@dataclass(frozen=True)
class Flight:
    path: tuple[Vec, ...]
    """The ball on each frame from contact."""
    events: tuple[live.LiveBallEvent, ...] = field(repr=False)
    barrel: Barrel | None = field(default=None, repr=False)

    def meets(self, target: Target) -> int | None:
        """The frame the hazard first gets the ball: hit, or caught."""
        for e in self.events:
            if e.hazard == target.id and (e.kind is live.LiveBallEventKind.CAPTURE
                                          or (target.kind in ("block", "cannon") and e.kind is live.LiveBallEventKind.HAZARD)):
                return e.frame
        return None

    def first(self) -> str | None:
        """What the ball touches first, by hazard id or surface."""
        for e in self.events:
            if e.kind is live.LiveBallEventKind.HAZARD and getattr(e, "result", None) == "pop":
                continue
            return e.hazard or e.surface or e.kind.name.lower()
        return None


def fly(hit: HitResult, luck: int, *, blocks: dict[str, str] | None = None, frames: int = 900) -> Flight:
    """The hit in its park, hazards rolling what the game would from this luck at contact.

    blocks: what each of Peach Garden's blocks really is. The game rolls that as the park loads, so it
    only matters after the ball has met one: a "?" is a used block until told otherwise."""
    stadium = hit.inputs.stadium
    options = live._Options(seed=0, hazards=True, mystery_blocks="used", star_plants=None,
                            max_frames=frames, roll_frames=420, stop_at=None)
    ball = live._LiveBall(stadium, options)
    ball.rng = Luck(luck)   # type: ignore[assignment]
    ball.hazards = [_Plant(h.spec, _sheet(stadium), ball)
                    if h.kind.value == "piranha" else h for h in ball.hazards]
    for hazard in ball.hazards:
        if blocks and hazard.id in blocks:
            hazard.variant = blocks[hazard.id]      # type: ignore[attr-defined]
            hazard.mesh = live._hazard_meshes(_sheet(stadium))[blocks[hazard.id]]
            hazard.rebuild()
    air = flight(hit)
    result = ball.run(air, hit.acceleration)
    if stadium is not Stadium.DK_JUNGLE:
        return Flight(result.trajectory, result.events)
    # A ball that lands short sets the barrel off as it rolls out past 52 m, so the whole path decides
    barrel = barrel_for(lands(air), result.trajectory, Luck(luck))
    if barrel is not None:
        ball = live._LiveBall(stadium, options)
        ball.hazards.append(_Rolling(barrel, ball))
        result = ball.run(air, hit.acceleration)
    return Flight(result.trajectory, result.events, barrel)


# ---- Planning ----

@dataclass(frozen=True)
class Plan:
    target: str
    stadium: str
    batter: str
    pitcher: str
    swing: dict[str, Any]
    """batting.swing()'s arguments, box_x being where to stand."""
    release_rng: tuple[int, int, int]
    """The hit's luck on the frame the pitch is released."""
    contact_rng: tuple[int, int, int]
    """The same at contact: the stat file's RNG1-3."""
    stadium_luck: int | None
    """The hazards' luck at contact. None leaves the game's own."""
    horizontal: int
    vertical: int
    power: int
    velocity: Vec
    contact: str
    arrives: int
    """Frames from contact to the hazard."""
    off_centre: float
    """How far from the aiming point the ball passes, in metres (from the barrel's middle, for one)."""
    path: tuple[Vec, ...] = field(repr=False)
    barrel: Barrel | None = field(default=None, repr=False)

    def __str__(self) -> str:
        s = self.swing
        stick = "+".join(v for v in (s["direction"], s["stick"]) if v != "none") or "no stick"
        return (f"{self.target}: {self.batter} v {self.pitcher}, {s['kind']} frame {s['contact_frame']}, "
                f"{stick}, box {s['box_x']:+.3f}; RNG {'/'.join(map(str, self.contact_rng))}, hazards' "
                f"{self.stadium_luck}; {self.contact} {self.horizontal}/{self.vertical}/{self.power}, "
                f"there on frame {self.arrives}, {self.off_centre:.2f} off centre")


def _segment(a: Vec, b: Vec, p: Vec) -> float:
    d = [q - r for q, r in zip(b, a)]
    size = sum(v * v for v in d)
    t = 0.0 if size == 0 else max(0.0, min(1.0, sum((q - r) * v for q, r, v in zip(p, a, d)) / size))
    return math.dist(p, [r + t * v for r, v in zip(a, d)])


def closest(path: Sequence[Vec], point: Vec) -> tuple[float, int]:
    """(distance, frame) of the path's nearest approach."""
    near = min(range(len(path)), key=lambda i: math.dist(path[i], point))
    return min((_segment(path[i], path[i + 1], point), i + 1)
               for i in range(max(0, near - 1), min(near + 1, len(path) - 1)))


def barrel_miss(path: Sequence[Vec], barrel: Barrel) -> tuple[float, int]:
    """(distance from the barrel's middle, frame) at their nearest, both moving."""
    best = (math.inf, 0)
    for i, (x, y, z) in enumerate(barrel.path):
        frame = barrel.fired + i
        if frame >= len(path):
            break
        best = min(best, (math.dist(path[frame], (x, y + 2.72, z)), frame))
    return best


@lru_cache(maxsize=None)
def _numbers(count: int, seed: int) -> tuple[Rng, ...]:
    """Luck a release can really have, 75 frames of windup and more after the last draw."""
    r = random.Random(seed)
    one, two = sorted(rng.settled(1, 120)), sorted(rng.settled(2, 120))
    return tuple(Rng(r.choice(one), r.choice(two), _plate()["at_play_at_release"]) for _ in range(count))


def _lucky(target: Target) -> Iterable[int]:
    """The hazards' luck to try: any for a block or tornado, one that gives a biting plant or fires
    the barrel for the rest. All of them can come up."""
    r = random.Random(target.id)
    while True:
        state = r.randrange(32768)
        first = Luck(state).below(100)
        if (target.kind == "piranha" and first >= 70) or (target.kind == "cannon" and first + 1 > 63):
            continue
        yield state


def _candidates(target: Target, batter: Character, pitcher: Character, tries: int, seed: int,
                kinds: Iterable[str], wide: float) -> Iterator[tuple[Forecast, Choice, Rng, HitResult]]:
    """Hits that leave roughly toward the hazard."""
    base = at_the_plate(batter, pitcher, target.stadium, _numbers(tries, seed)[0])
    groups: dict[Any, list[tuple[Choice, HitInputs]]] = {}
    for choice in hits.choices(base.at_bat, kinds=kinds, aims=base.aims(10)):
        inputs = hits.inputs_for(base.at_bat, choice)
        if choice.kind == "charge":
            up, down = base.charges[choice.contact_frame]
            inputs = replace(inputs, charge_power_up=up, charge_power_down=down)
        made, _ = hits.recipe(inputs)
        groups.setdefault(made, []).append((choice, inputs))
    for at_release in _numbers(tries, seed):
        coming = at_release.step(base.frames)
        for made, swings in groups.items():
            h, v = made.angles(coming)
            across = 90 - h * 360 / 4096        # 0 is straight away, positive toward x > 0
            if abs(across - target.bearing) > wide or not -100 < hits._signed(v) < 700:
                continue
            for choice, inputs in swings:
                yield base, choice, at_release, simulate_hit(replace(inputs, rng=coming.values))


def _reaches(target: Target, hit: HitResult) -> tuple[float, int] | None:
    """The flight alone, before anything is touched: how near the hazard it comes, and when."""
    path = hit.trajectory
    x, _, z = target.at
    if hit.distance < math.hypot(x, z) - 6 and target.kind != "piranha":
        return None
    return closest(path, target.at)


def _barrel(hit: HitResult, luck: int, target: Target) -> Barrel | None:
    air = flight(hit)
    barrel = barrel_for(lands(air), air, Luck(luck))
    return barrel if barrel is not None and barrel.cannon == target.id else None


def _meets_barrel(hit: HitResult, target: Target) -> list[float]:
    """How near the ball in the air comes to this cannon's barrel, if it can set that one off."""
    x, _, z = hit.landing_location
    if z > 0 and abs(math.degrees(math.atan2(x, z))) >= 18 and (x < 0) != (target.at[0] > 0):
        return []
    air = flight(hit)
    for luck in _SAMPLE_LUCK:
        barrel = barrel_for(lands(air), air, Luck(luck))
        if barrel is not None and barrel.cannon == target.id:
            return [barrel_miss(air, barrel)[0]]
    return []


_SAMPLE_LUCK = tuple(random.Random(1).sample(range(32768), 40))


def plan(target: Target | str, *, batters: Iterable[Character] | None = None,
         pitcher: Character | None = None, tries: int = 40, seed: int = 0, within: float = 1.0,
         kinds: Iterable[str] = ("slap", "charge"), each: int = 3) -> list[Plan]:
    """Ways to hit it, the most central first, up to `each` per batter. within: how far off centre
    a plan may be. No emulator."""
    target = targets()[target] if isinstance(target, str) else target
    pitcher = pitcher or Character.parse("Mario")
    if target.kind == "cannon":
        within = max(within, 2.5)
    out: list[Plan] = []
    for batter in batters or Character:
        if batter is pitcher:
            continue
        lucky = iter(_lucky(target))
        found: list[Plan] = []
        near = []
        for n, (base, choice, numbers, hit) in enumerate(_candidates(
                target, batter, pitcher, tries, seed, kinds, 45 if target.kind == "cannon" else 9)):
            if target.kind == "cannon":
                if 52 < hit.distance < 90 and hit.hang_frames > 120 and hits.is_fair(hit):
                    near += [(miss, n, base, choice, numbers, hit) for miss in _meets_barrel(hit, target)
                             if miss <= within]
                continue
            got = _reaches(target, hit)
            if got is not None and got[0] <= within:
                near.append((got[0], n, base, choice, numbers, hit))
        near.sort(key=lambda c: c[:2])
        for _, _, base, choice, numbers, hit in near[:5 * each]:
            luck = next(lucky)
            if target.kind == "cannon":
                luck = next(n for n in lucky if _barrel(hit, n, target))
            flown = fly(hit, luck)
            got = flown.meets(target)
            if got is None:
                continue
            miss = (barrel_miss(flown.path, flown.barrel) if flown.barrel else closest(flight(hit), target.at))[0]
            frame = got
            found.append(Plan(
                target.id, target.stadium.label, batter.label, pitcher.label,
                base.swing_args(hits.Hit(choice, hit)), numbers.values, hit.inputs.rng, luck,
                hit.horizontal_angle, hits._signed(hit.vertical_angle), hit.power,
                tuple(hit.velocity), hit.contact_type.name, frame, miss, flown.path, flown.barrel))
            if len(found) >= each:
                break
        out += sorted(found, key=lambda p: p.off_centre)[:each]
    return sorted(out, key=lambda p: p.off_centre)


# ---- Making the hit ----

@dataclass
class Frame:
    """The ball and hazards on one simulated frame of the live ball, unrounded."""
    since_hit: int
    ball: Vec
    velocity: Vec
    push: Vec
    """The hit's steady acceleration."""
    result: int
    """AtBat_ContactResult: 4 once a fielder has it."""
    hit_hazard: bool
    held: bool
    """A plant or tornado has the ball."""
    luck: int
    status: int
    objects: bytes = field(repr=False)
    fielders: tuple[Vec, ...] = ()
    """Where they are, by position."""
    knocked: tuple[int, ...] = ()
    """Fielders knocked out, by position."""
    heads: tuple[Vec, ...] = ()
    """Each plant's head joint, before the plant's own place, turn and size."""


_BALL = batting.G_BALL


def _reads(pen: Bullpen) -> list[tuple[int, int]]:
    from .fielding import FIELDER_SIZE, G_FIELDERS
    count = pen.read(COLLISION + 0x30, 4)
    return ([(_BALL, 12), (_BALL + 0x318, 24), (_BALL + 0x1B60, 0x98), (COLLISION, 0x70),
             (msb.A.GameControlStateCurr, 1), (pen.read(COLLISION, 4), count * OBJECT_SIZE)]
            + [(G_FIELDERS + i * FIELDER_SIZE + at, n) for i in range(9) for at, n in ((0, 12), (0x210, 1))] + _heads(pen))


def _heads(pen: Bullpen) -> list[tuple[int, int]]:
    """Where Yoshi Park's plants keep their head joints' matrices (sta_c3.c PLANT_BONE_HEAD)."""
    if pen.read(batting.STADIUM) != list(Stadium).index(Stadium.YOSHI_PARK):
        return []
    follow = lambda addr: pen.read(addr, 4)     # noqa: E731
    first = follow(COLLISION)
    bones = [follow(follow(follow(follow(first + i * OBJECT_SIZE + 0x74)) + 0x18) + 16 * 4)
             for i in range(6)]
    return [(follow(bone + 0xEC), 48) for bone in bones]


def _frame(raw: bytes, sizes: list[int]) -> Frame:
    at, parts = 0, []
    for n in sizes:
        parts.append(raw[at:at + n])
        at += n
    ball = struct.unpack(">3f", parts[0])
    moving = struct.unpack(">6f", parts[1])
    flags = parts[2]
    h = lambda o: struct.unpack_from(">h", flags, o - 0x1B60)[0]    # noqa: E731
    return Frame(h(0x1B66), ball, moving[:3], moving[3:], h(0x1B7A),
                 bool(flags[0x1BF1 - 0x1B60] or flags[0x1BF2 - 0x1B60]),
                 bool(flags[0x1BF3 - 0x1B60]), struct.unpack_from(">h", parts[3], 0x66)[0],
                 parts[4][0], parts[5], tuple(struct.unpack(">3f", p) for p in parts[6:24:2]),
                 tuple(i for i in range(9) if parts[7 + 2 * i][0]),
                 tuple(struct.unpack(">12f", m)[3::4] for m in parts[24:]))


@dataclass
class Played:
    """The planned hit as the game played it."""
    plan: Plan
    swing: batting.Swing
    rng_at_contact: tuple[int, int, int]
    luck: int
    frames: list[Frame] = field(repr=False)
    """From contact on."""
    predicted: Flight = field(repr=False)
    """The plan flown again with what the park's hidden blocks turned out to be."""

    @property
    def same_hit(self) -> bool:
        s, p = self.swing, self.plan
        return (s.contact and (s.horizontal_angle, hits._signed((s.vertical_angle or 0) % 4096),
                               s.horizontal_power) == (p.horizontal, p.vertical, p.power))

    def reached(self) -> int | None:
        """The frame the target first had the ball in the game."""
        target = targets()[self.plan.target]
        if target.kind == "cannon":     # its barrel, wherever that has got to
            barrel = self.plan.barrel
            for f in self.frames:
                if f.hit_hazard and barrel:
                    n = f.since_hit - barrel.fired
                    near = 0 <= n < len(barrel.path) and math.dist(f.ball, barrel.path[n]) < 8
                    return f.since_hit if near else None
            return None
        for f in self.frames:
            if target.kind == "block" and f.hit_hazard or target.kind in ("tornado", "piranha") and f.held:
                x, _, z = target.at
                if math.hypot(f.ball[0] - x, f.ball[2] - z) < 9:
                    return f.since_hit
                return None
        return None

    def misses(self) -> list[tuple[int, float]]:
        """(frame, metres between the predicted ball and the real one)."""
        return [(f.since_hit, math.dist(self.predicted.path[f.since_hit], f.ball)) for f in self.frames
                if f.since_hit < len(self.predicted.path)]


def boot(plan: Plan, out_dir: Path) -> Path:
    """hud.json for the plan's at-bat."""
    park = next(s for s in Stadium if s.label == plan.stadium)
    batter, pitcher = Character.parse(plan.batter), Character.parse(plan.pitcher)
    rest = [c for c in Character if c not in (batter, pitcher)]
    captains = [c for c in rest if c.is_captain]
    # The batter leads off, and the pitcher is home's first
    away = [batter, captains[0]] + [c for c in rest if c not in captains][:7]
    home = [pitcher, captains[1]] + [c for c in rest if c not in captains][7:14]
    return hud.boot_hud(out_dir, innings_selected=3, inning=1, half="top", outs=0, batter=0,
                        roster_away=[c.label for c in away], roster_home=[c.label for c in home],
                        captains=(1, 1), positions=[0, 3, 5, 2, 4, 6, 8, 1, 7],
                        home_player="Bullpen 2", stadium=list(Stadium).index(park))


def play(plan: Plan, *, frames: int = 600, out_dir: Path | None = None, **pen_args) -> Played:
    """Boot the at-bat and make the hit, the fielders left standing."""
    with tempfile.TemporaryDirectory(prefix="bullpen-hazard-") as tmp:
        boot(plan, Path(out_dir or tmp))
        with Bullpen(hud=Path(out_dir or tmp) / "hud.json", **pen_args) as pen:
            msb.wait_for_pitch_ready(pen)
            charge = plan.swing["kind"] == "charge"
            batting.pitch(pen, 1, "curve",
                          on_windup=(lambda: pen.pad(0, buttons=["A"])) if charge else None)
            now = rng.read_rng(pen)
            if now.at_play != plan.release_rng[2]:
                raise BullpenError(f"released {now.at_play} frames into the pitch, not {plan.release_rng[2]}")
            rng.write(pen, *plan.release_rng[:2])
            swung = batting.swing(pen, port=0, **plan.swing)
            if not swung.contact:
                raise BullpenError("the swing missed")
            contact = tuple(pen.read(rng.CONTACT_RNG, 2, count=3))
            reads = _reads(pen)
            sizes = [n for _, n in reads]
            # Now exactly: a roaming Klaptrap draws until the ball is hit, and the cannons roll on the
            # next frame
            luck = pen.read(RNG_STATE, type="s16")
            if plan.stadium_luck is not None:
                luck = plan.stadium_luck
                pen.write(RNG_STATE, luck, 2)
            first = pen.step(1, read=reads)["data"]
            rest = pen.step(frames, read=reads, every=1,
                            until=[msb.cond(msb.A.GameControlStateCurr, msb.LIVE_BALL, "!=")])
            seen = [_frame(raw, sizes) for raw in [first, *rest["samples"]]]
    kept: list[Frame] = []
    for f in seen:
        if f.status == msb.LIVE_BALL and (not kept or f.since_hit > kept[-1].since_hit):
            kept.append(f)
    hit = simulate_again(plan)
    blocks = {}
    if plan.stadium == Stadium.PEACH_GARDEN.label and kept:
        for n, block in enumerate(_BLOCK_ORDER):
            variant = kept[0].objects[n * OBJECT_SIZE + 0xA2]
            blocks[block] = ("brick", "used", "note")[variant]
    return Played(plan, swung, contact, luck, kept, fly(hit, luck, blocks=blocks))


_BLOCK_ORDER = ("mystery-0", "mystery-1", "mystery-2", "mystery-3", "mystery-4", "note-0", "note-1", "used-0",
                "mystery-5", "note-2", "note-3", "used-1", "used-2", "brick-0", "used-3", "brick-1")
"""gardenBlockPlacements (sta_c4.c), which the game's objects follow."""


def simulate_again(plan: Plan) -> HitResult:
    """pyrio's hit for a plan, from the plan's own fields."""
    park = next(s for s in Stadium if s.label == plan.stadium)
    base = at_the_plate(Character.parse(plan.batter), Character.parse(plan.pitcher), park,
                        Rng(*plan.release_rng))
    s = plan.swing
    sign = 1 if base.at_bat.batting_hand is Hand.RIGHT else -1
    aim = hits.aim_at(base.at_bat.batter, sign * (base.at_bat.ball_x - s["box_x"]))
    inputs = hits.inputs_for(base.at_bat, Choice(s["kind"], s["contact_frame"], s["direction"], s["stick"], aim),
                             base.rng)
    if s["kind"] == "charge":
        up, down = base.charges[s["contact_frame"]]
        inputs = replace(inputs, charge_power_up=up, charge_power_down=down)
    return simulate_hit(inputs)


# ---- Measuring ----

def _measure(who: str) -> tuple[str, dict[str, Any], list[list[float]]]:
    """One character's row as a batter, and as a pitcher."""
    one = Character.parse(who)
    other = Character.parse("Luigi" if who == "Mario" else "Mario")

    def pitch(batter: Character, pitcher: Character) -> tuple[dict[str, Any], list[list[float]]]:
        made = Plan("plant-0", Stadium.MARIO_STADIUM.label, batter.label, pitcher.label, {}, (0, 0, 0),
                    (0, 0, 0), None, 0, 0, 0, (0, 0, 0), "", 0, 0, ())
        with tempfile.TemporaryDirectory(prefix="bullpen-plate-") as tmp:
            boot(made, Path(tmp))
            with Bullpen(hud=Path(tmp) / "hud.json") as pen:
                msb.wait_for_pitch_ready(pen)
                batting.pitch(pen, 1, "curve", on_windup=lambda: pen.pad(0, buttons=["A"]))
                box = batting.read_batter(pen).box
                full, down = struct.unpack(">2h", pen.read_bytes(batting.G_BATTER + 0x70, 4))
                path = []
                for n in range(120):
                    ball = batting.read_pitch(pen).ball
                    path.append([n, *(round(v, 6) for v in ball)])
                    if ball[2] < -0.3 or pen.read(batting.A.PitcherActionState) != msb.IN_AIR:
                        break
                    pen.run(frames=1)
        return {"full": full, "down": down, "z": round(box[2], 6), "y": round(box[1], 6)}, path[-9:]

    return who, pitch(one, other)[0], pitch(other, one)[1]


def measure() -> dict[str, Any]:
    """What plate.json holds, read out of the game again: two short boots per character."""
    from concurrent.futures import ProcessPoolExecutor
    with ProcessPoolExecutor(6) as pool:
        rows = list(pool.map(_measure, [c.label for c in Character]))
    return {**{k: _plate()[k] for k in ("about", "windup", "at_play_at_release")},
            "pitchers": {who: path for who, _, path in rows}, "batters": {who: row for who, row, _ in rows}}


# ---- Command line ----

def first_plan(target: str, batter: Character, pitcher: Character | None = None) -> Plan | None:
    """A way for this character to do it, looking harder until there is one. None says no more than
    that 200 draws of luck held none."""
    for tries, within in ((6, 1.0), (40, 2.5), (160, 3.5)):
        made = plan(target, batters=[batter], pitcher=pitcher, tries=tries, within=within, each=1)
        if made:
            return made[0]
    return None


def _first(job: tuple[str, str]) -> Plan | None:
    target, batter = job
    # A character can't pitch to itself in one game
    pitcher = "Luigi" if batter == "Mario" else "Mario"
    return first_plan(target, Character.parse(batter), Character.parse(pitcher))


def report(played: Played) -> str:
    """The plan against the game, a line each."""
    p = played.plan
    reached = played.reached()
    until = [d for f, d in played.misses() if f < (reached or p.arrives)]
    return "\n".join([
        str(p),
        f"  the hit: {'as planned' if played.same_hit else 'NOT the one planned'}",
        f"  {p.target}: planned on frame {p.arrives}, "
        + (f"reached on frame {reached}" if reached else "NOT reached"),
        f"  furthest from the planned path before that: {max(until, default=0.0):.4f} m",
    ])


def main(argv: Sequence[str] | None = None) -> int:
    from concurrent.futures import ProcessPoolExecutor
    parser = argparse.ArgumentParser(prog="python -m bullpen.hazards", description=(__doc__ or "").split("\n")[0])
    sub = parser.add_subparsers(dest="do", required=True)
    sub.add_parser("list", help="every hazard a hit can be aimed at")
    for name, says in (("who", "which characters can do it, and how"), ("plan", "work hits out, no game"),
                       ("play", "work a hit out, then make it in the game")):
        one = sub.add_parser(name, help=says)
        one.add_argument("target", nargs="+", choices=list(targets()), metavar="target")
        if name != "who":
            one.add_argument("--batter", action="append", type=Character.parse,
                             help="who bats (repeatable; default: whoever can)")
            one.add_argument("--pitcher", type=Character.parse)
            one.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)
    if args.do == "list":
        for t in targets().values():
            print(f"{t.id:10} {t.stadium.label:16} {t.at[0]:7.1f} {t.at[1]:6.1f} {t.at[2]:6.1f}")
        return 0
    failed = 0
    with ProcessPoolExecutor(6) as pool:
        for target in args.target:
            if args.do == "who":
                made = list(pool.map(_first, [(target, c.label) for c in Character]))
                print(f"{target}: {sum(m is not None for m in made)} of {len(made)} characters")
                for c, m in zip(Character, made):
                    print(f"  {m if m else f'{c.label}: no way found'}")
                continue
            batters = args.batter
            if not batters:
                batters = random.Random(f"{target}{args.seed}").sample(
                    [c for c in Character if c is not (args.pitcher or Character.parse("Mario"))], 4)
            made = plan(target, batters=batters, pitcher=args.pitcher, seed=args.seed)
            if not made:
                print(f"{target}: no way found for {', '.join(c.label for c in batters)}")
                failed += 1
            elif args.do == "plan":
                print("\n".join(map(str, made)))
            else:
                # Fielders make for the ball, and a plant would sooner bite one, so the quickest there first
                for one in sorted(made, key=lambda p: p.arrives)[:3]:
                    played = play(one)
                    print(report(played))
                    if played.same_hit and played.reached() == one.arrives:
                        break
                else:
                    failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
