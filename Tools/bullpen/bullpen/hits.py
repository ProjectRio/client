"""Which hits a pitch allows, and which random numbers a hit needs. No emulator needed.

The game decides a hit from the swing (its kind, the swing frame the bat meets the ball on, the
stick, where on the bat the ball is met) and the random numbers of that one frame (rng.py):

- the horizontal angle is s1 modulo a range the swing frame and stick pick,
- one draw picks the vertical zone, by weights the batter, contact and stick set,
- the vertical angle is the drawn s1 modulo that zone's range,
- the power has nothing random in it, except in a bunt.

A pitch crosses the batter on one frame whatever the batter does, so the random numbers at contact
are the same for every swing at it. menu() goes through the swings for known numbers. solve() goes
the other way: from a wanted hit to the swings and numbers that give it, and whether they can
happen. pyrio.sim makes and flies every hit; the ranges it draws from are read here to search them
quickly, and tests/test_rng.py checks the two agree.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field, replace
from functools import lru_cache
from itertools import islice
from typing import Iterable, Iterator

from pyrio import Character, Hand, InputDirection, SwingType
from pyrio.sim import HitInputs, HitResult, play_out, simulate_hit
from pyrio.sim import _tables as tables
from pyrio.sim._hit import _Simulation

from . import rng as _rng
from .rng import SEEDS, Rng, remainder

FRAMES = {"slap": range(2, 11), "charge": range(3, 10), "star": range(2, 11), "bunt": (0,)}
KINDS = tuple(FRAMES)
_SWINGS = {"slap": SwingType.SLAP, "charge": SwingType.CHARGE, "star": SwingType.STAR,
           "bunt": SwingType.BUNT}
DIRECTIONS = ("none", "pull", "push")
STICKS = ("none", "up", "down")
AIMS = tuple(range(0, 201, 10))
"""contactQualityAbsolute values tried: 100 is dead centre."""
SHORTEST_FENCE = 70
"""No flight that first lands nearer than this leaves a park (the least pyrio gives is 76, at DK
Jungle)."""
UNITS = 4096 / 360      # raw angle units per degree
_FOLD_UP, _FOLD_DOWN = 0x400, -0x400


@dataclass(frozen=True)
class Choice:
    """What the batter does: batting.swing()'s arguments."""
    kind: str
    """slap, charge, star or bunt."""
    contact_frame: int
    direction: str = "none"
    """none, pull or push."""
    stick: str = "none"
    """none, up or down, as held at contact. Down lifts the ball, up keeps it down."""
    aim: float = 100

    def swing_args(self) -> dict:
        """For batting.swing (not for a bunt)."""
        return {"kind": "slap" if self.kind == "star" else self.kind, "star": self.kind == "star",
                "contact_frame": self.contact_frame, "direction": self.direction,
                "stick": self.stick, "aim": self.aim}

    def __str__(self) -> str:
        stick = "+".join(s for s in (self.direction, self.stick) if s != "none") or "no stick"
        at = "" if self.kind == "bunt" else f" frame {self.contact_frame}"
        return f"{self.kind}{at}, {stick}, aim {self.aim:g}"


@dataclass(frozen=True)
class Goal:
    """The hit wanted. Every field left None is free. Angles are degrees: horizontal 0 is straight
    up the middle and positive is toward left field; vertical 0 is level."""
    horizontal: tuple[float, float] | None = None
    vertical: tuple[float, float] | None = None
    power: tuple[float, float] | None = None
    distance: tuple[float, float] | None = None
    """From home plate to where it first lands."""
    hang_frames: tuple[float, float] | None = None
    height: tuple[float, float] | None = None
    land_near: tuple[float, float, float] | None = None
    """(x, z, radius) the ball must first land in."""
    fair: bool | None = None
    """Judged where the ball first lands."""
    contact: tuple[str, ...] | None = None
    """Contact types: SOUR, NICE, PERFECT."""
    outcome: str | None = None
    """How pyrio plays the ball out with no fielders: home_run, foul, ground_rule_double..."""

    @classmethod
    def near(cls, horizontal: float | None = None, vertical: float | None = None,
             power: float | None = None, *, angle: float = 2.0, power_by: float = 3, **more) -> Goal:
        """A hit within `angle` degrees and `power_by` power of these."""
        around = lambda v, by: None if v is None else (v - by, v + by)  # noqa: E731
        return cls(horizontal=around(horizontal, angle), vertical=around(vertical, angle),
                   power=around(power, power_by), **more)

    @classmethod
    def raw(cls, horizontal: int | None = None, vertical: int | None = None,
            power: int | None = None, *, angle: int = 0, power_by: int = 0) -> Goal:
        """The angles and power as the game and stat files hold them, 4096 to a turn."""
        by = angle + 0.01
        h = None if horizontal is None else ((horizontal - 1024 - by) / UNITS,
                                             (horizontal - 1024 + by) / UNITS)
        v = None if vertical is None else ((_signed(vertical) - by) / UNITS,
                                           (_signed(vertical) + by) / UNITS)
        p = None if power is None else (power - power_by, power + power_by)
        return cls(horizontal=h, vertical=v, power=p)

    @classmethod
    def parse(cls, data: dict) -> Goal:
        """From JSON, as in a play plan: lists for ranges."""
        known = {f for f in cls.__dataclass_fields__}
        if set(data) - known:
            raise ValueError(f"a goal has {', '.join(sorted(known))}, not "
                             f"{', '.join(sorted(set(data) - known))}")
        return cls(**{k: tuple(v) if isinstance(v, list) else v for k, v in data.items()})

    def angles_ok(self, horizontal: int, vertical: int) -> bool:
        """Raw final angles against the goal's."""
        if self.horizontal is not None:
            turn = (horizontal - 1024 + 2048) % 4096 - 2048
            if not self.horizontal[0] * UNITS <= turn <= self.horizontal[1] * UNITS:
                return False
        return self.vertical is None or (
            self.vertical[0] * UNITS <= _signed(vertical) <= self.vertical[1] * UNITS)

    def contact_ok(self, contact_type: int) -> bool:
        name = ("SOUR", "NICE", "PERFECT", "NICE", "SOUR")[contact_type]
        return self.contact is None or name in {c.upper() for c in self.contact}

    def matches(self, hit: HitResult) -> bool:
        def inside(value, span):
            return span is None or span[0] <= value <= span[1]
        if not (self.angles_ok(hit.horizontal_angle, hit.vertical_angle)
                and self.contact_ok(hit.contact_type.id) and inside(hit.power, self.power)
                and inside(hit.distance, self.distance)
                and inside(hit.hang_frames, self.hang_frames)
                and inside(hit.max_height, self.height)):
            return False
        x, _, z = hit.landing_location
        if self.land_near is not None and math.dist((x, z), self.land_near[:2]) > self.land_near[2]:
            return False
        if self.fair is not None and self.fair != is_fair(hit):
            return False
        if self.outcome is None:
            return True
        # play_out takes a tenth of a second, so skip it for balls that can't leave any park
        if self.outcome == "home_run" and hit.distance < SHORTEST_FENCE:
            return False
        return play_out(hit).outcome.value == self.outcome


def _signed(angle: int) -> int:
    return angle - 4096 if angle > 2048 else angle


def is_fair(hit: HitResult) -> bool:
    x, _, z = hit.landing_location
    return abs(x) <= z


# ---- Swings ----

def offset(character: Character, aim: float) -> float:
    """How far across the bat the ball is met for this contactQualityAbsolute, from the batter's
    own side: 0 at 100, negative (near) below it."""
    a = character.attributes
    return ((aim - 100) / 100 * a.horizontal_range_far if aim >= 100
            else (100 - aim) / 100 * a.horizontal_range_near)


def aim_at(character: Character, across: float) -> float:
    """The contactQualityAbsolute of a ball met this far across the bat: offset(), backwards."""
    a = character.attributes
    return 100 + 100 * across / a.horizontal_range_far if across >= 0 else (
        100 - 100 * across / a.horizontal_range_near)


def inputs_for(at_bat: HitInputs, choice: Choice, rng: Rng | None = None) -> HitInputs:
    """at_bat (who bats against which pitch, from tas.read_at_bat or your own HitInputs) with this
    swing. at_bat's ball_x is where the ball crosses."""
    right = at_bat.batting_hand is Hand.RIGHT
    held = InputDirection(0)
    if choice.direction != "none":
        held |= (InputDirection.LEFT if (choice.direction == "pull") == right
                 else InputDirection.RIGHT)
    if choice.stick != "none":
        held |= InputDirection.UP if choice.stick == "up" else InputDirection.DOWN
    across = offset(at_bat.batter, choice.aim)
    charge = choice.kind == "charge"
    return replace(
        at_bat, swing=_SWINGS[choice.kind], input_direction=held,
        batter_x=at_bat.ball_x - (across if right else -across), swing_frame=choice.contact_frame,
        charge_power_up=(at_bat.charge_power_up or 1.0) if charge else 0.0,
        charge_power_down=at_bat.charge_power_down if charge else 0.0,
        rng=at_bat.rng if rng is None else rng.values)


def choices(at_bat: HitInputs, *, kinds: Iterable[str] = ("slap", "charge"),
            frames: Iterable[int] | None = None, directions: Iterable[str] = DIRECTIONS,
            sticks: Iterable[str] = STICKS,
            aims: Iterable[float] = AIMS) -> Iterator[Choice]:
    """Every swing worth trying. A star swing's vertical angle ignores the stick up and down."""
    near, far = at_bat.batter.attributes.bat_reach
    right = at_bat.batting_hand is Hand.RIGHT
    aims = [a for a in aims if near <= (offset(at_bat.batter, a) if right
                                        else -offset(at_bat.batter, a)) <= far]
    wanted = None if frames is None else set(frames)
    for kind in kinds:
        if kind not in FRAMES:
            raise ValueError(f"a swing is {', '.join(KINDS)}, not {kind}")
        for frame in FRAMES[kind]:
            if wanted is not None and kind != "bunt" and frame not in wanted:
                continue
            for direction in directions:
                for stick in (sticks if kind in ("slap", "charge") else ("none",)):
                    for aim in aims:
                        yield Choice(kind, frame, direction, stick, aim)


@dataclass(frozen=True)
class Recipe:
    """The ranges one swing's angles are drawn from. Swings with the same recipe leave at the same
    angles for the same random numbers."""
    low: int
    span: int
    mirrored: bool
    weights: tuple[int, ...] | None
    """The five vertical zones' weights, or None if nothing is drawn."""
    zones: tuple[tuple[int, int], ...]
    """Each zone's (low, high) vertical angles; just one if nothing is drawn."""

    def horizontal(self, s1: int) -> int:
        angle = self.low + (remainder(s1, self.span) if self.span else 0) + 0x400
        if self.mirrored:
            angle = 0x800 - angle if angle <= 0x800 else 0x1800 - angle
        return angle % 0x1000

    def vertical(self, s1: int) -> int:
        """From s1 after the draw, before folding."""
        zone = 0
        if self.weights is not None:
            total = sum(self.weights)
            left = abs(s1) % total if total > 1 else 0
            for zone, weight in enumerate(self.weights):
                if left < weight:
                    break
                left -= weight
            else:
                zone = 0
        low, high = self.zones[zone]
        return low + (remainder(s1, high - low) if high != low else 0)

    def drawn(self, rng: Rng) -> int:
        total = sum(self.weights) if self.weights is not None else 0
        return rng.s1 + (_rng.draw_offset(rng.s2, rng.at_play, total) if total > 1 else 0)

    def angles(self, rng: Rng) -> tuple[int, int]:
        return fold(self.horizontal(rng.s1), self.vertical(self.drawn(rng)))


def fold(horizontal: int, vertical: int) -> tuple[int, int]:
    """Past straight up or down, the ball leaves the other way."""
    if vertical > _FOLD_UP:
        return (horizontal + 0x800) % 0x1000, 0x800 - vertical
    if vertical < _FOLD_DOWN:
        return (horizontal + 0x800) % 0x1000, vertical + 0x1000
    return horizontal, vertical + 0x1000 if vertical < 0 else vertical


def recipe(inputs: HitInputs) -> tuple[Recipe, int]:
    """The swing's recipe and its contact type (0 to 4). Not for bunts."""
    sim = _Simulation(inputs)
    sim._contact_type()
    contact = sim.contact_type
    charge = 0 if sim.swing == 0 else 1
    left = InputDirection.LEFT in inputs.input_direction
    right = InputDirection.RIGHT in inputs.input_direction
    side = 0 if not (left or right) else (1 if (left and not right) == sim.is_right_handed else 2)
    low, high = tables.HORIZONTAL_ANGLE_RANGES[side][charge][inputs.swing_frame]
    if sim.removes_slice:
        low, high = tables.REMOVE_SLICE_ANGLES.get((side, charge, inputs.swing_frame), (low, high))
    weights = None
    if sim.captain_star_active:
        zones = (tables.CAPTAIN_STAR_VERTICAL_ANGLES[sim.captain_star_active - 1][contact],)
    elif sim.is_moonshot:
        zones = (tables.VERTICAL_ZONE_ANGLES[1][contact][2],)
    elif sim.star_swing:
        zones = (tables.STAR_SWING_VERTICAL_ANGLES[sim.star_swing - 1][contact],)
    else:
        up = InputDirection.UP in inputs.input_direction
        down = InputDirection.DOWN in inputs.input_direction and not up
        flags = (tables.HIT_TYPE_UNSET_ROW if sim.hit_type < 0
                 else tables.HIT_TYPE_EFFECTS[sim.hit_type])[3 - sim.easy]
        # calculateVerticalAngle: a 1 in the top or bottom digit always forces a high fly, a 2
        # unless the stick is down, a 3 unless it is up
        digit = (flags >> 24) & 0xF or flags & 0xF
        if digit and not (digit == 2 and down) and not (digit == 3 and up):
            zones = (tables.FORCED_VERTICAL_ANGLES[1],)
        else:
            w = [weight if flags & (0xF << (5 - i)) else 0 for i, weight in enumerate(
                tables.VERTICAL_ZONE_WEIGHTS[sim.vertical_trajectory][charge][sim.easy][contact])]
            if down:
                w = [0, w[1], w[2], w[3], w[4] + w[0]]
            elif up:
                w = [w[0] + w[3] + w[4], w[1], w[2], 0, 0]
            weights = tuple(w)
            zones = tuple(tables.VERTICAL_ZONE_ANGLES[charge][contact])
    return Recipe(low, abs(high - low), not sim.is_right_handed, weights,
                  tuple((z[0], z[1]) for z in zones)), contact


# ---- Every hit a pitch allows ----

@dataclass(frozen=True)
class Hit:
    choice: Choice
    result: HitResult = field(repr=False)

    def to_dict(self) -> dict:
        r = self.result
        return {"swing": asdict(self.choice), "contact": r.contact_type.name,
                "horizontal": round(r.horizontal_angle_deg, 1),
                "vertical": round(_signed(r.vertical_angle) / UNITS, 1), "power": r.power,
                "distance": round(r.distance, 1), "hang_frames": r.hang_frames,
                "height": round(r.max_height, 1), "fair": is_fair(r),
                "landing": [round(c, 1) for c in r.landing_location],
                "raw": {"horizontal": r.horizontal_angle, "vertical": r.vertical_angle}}


def menu(at_bat: HitInputs, rng: Rng, goal: Goal = Goal(), limit: int | None = None,
         charges: dict[int, tuple[float, float]] | None = None, **which) -> list[Hit]:
    """Every hit the batter can make with these random numbers at contact, farthest first: one for
    each different result, limited to those that meet the goal. `which` goes to choices().

    Playing a ball out to its outcome is slow (0.1 s), so when the goal has one, a limit saves most
    of the time. charges: the charge (up, down) a charge swing has by its contact frame, since an
    earlier swing has charged for less; at_bat's own if not given."""
    flight = replace(goal, outcome=None)
    known: dict[tuple, tuple[Recipe, int]] = {}
    out: list[Hit] = []
    seen = set()
    for choice in choices(at_bat, **which):
        inputs = inputs_for(at_bat, choice, rng)
        if choice.kind == "charge" and charges:
            up, down = charges[choice.contact_frame]
            inputs = replace(inputs, charge_power_up=up, charge_power_down=down)
        if choice.kind != "bunt":
            made, contact = recipe(inputs)
            if not goal.contact_ok(contact) or not goal.angles_ok(*made.angles(rng)):
                continue
        result = simulate_hit(inputs)
        same = (choice.kind, result.horizontal_angle, result.vertical_angle, result.power,
                result.contact_type)
        if same in seen or not flight.matches(result):
            continue
        seen.add(same)
        out.append(Hit(choice, result))
    out.sort(key=lambda h: -h.result.distance)
    if goal.outcome is not None:
        out = islice((h for h in out if goal.matches(h.result)), limit)
    return list(islice(out, limit))


def grouped(at_bat: HitInputs, goal: Goal, **which) -> dict[Recipe, list[Choice]]:
    """The swings that can meet the goal's contact type, by recipe."""
    out: dict[Recipe, list[Choice]] = {}
    for choice in choices(at_bat, **which):
        if choice.kind == "bunt":
            continue
        made, contact = recipe(inputs_for(at_bat, choice))
        if goal.contact_ok(contact):
            out.setdefault(made, []).append(choice)
    return out


def first_hit(at_bat: HitInputs, rng: Rng, goal: Goal,
              groups: dict[Recipe, list[Choice]]) -> Hit | None:
    """A swing that meets the goal with these numbers, or None."""
    for made, swings in groups.items():
        if goal.angles_ok(*made.angles(rng)):
            for choice in swings:
                result = simulate_hit(inputs_for(at_bat, choice, rng))
                if goal.matches(result):
                    return Hit(choice, result)
    return None


def find_waits(at_bat: HitInputs, contact_rng: Rng, goal: Goal, *, waits: Iterable[int] = range(601),
               limit: int = 5, **which) -> list[tuple[int, Hit]]:
    """How long to hold the same pitch for the goal to come up. contact_rng is the state at contact
    with no wait. Only for a pitch nothing draws in: a human pitcher's, to a human batter."""
    groups = grouped(at_bat, goal, **which)
    out: list[tuple[int, Hit]] = []
    state, done = contact_rng, 0
    for wait in sorted(waits):
        state, done = state.step(wait - done), wait
        hit = first_hit(at_bat, state, goal, groups)
        if hit is not None:
            out.append((wait, hit))
            if len(out) >= limit:
                break
    return out


# ---- From a hit to the random numbers ----

@dataclass(frozen=True)
class Solution:
    """One swing that can make the goal, and the random numbers it needs."""
    choice: Choice
    recipe: Recipe = field(repr=False)
    s1: tuple[int, ...] = field(repr=False)
    """Every s1 at contact with the right horizontal angle, whether or not it can come up."""
    share: float
    """The share of all (s1, s2) pairs that meet the goal's angles and power."""
    reachable_share: float
    """The same share among the pairs that can come up at contact. 0 means it can't happen."""
    example: Rng | None
    """Numbers that can come up and give the whole goal, checked with pyrio."""
    hit: HitResult | None = field(repr=False)

    @property
    def reachable(self) -> bool:
        return self.example is not None

    def to_dict(self) -> dict:
        out = {"swing": asdict(self.choice), "reachable": self.reachable,
               "share_of_all_rng": self.share, "share_of_reachable_rng": self.reachable_share,
               "s1_values": list(self.s1[:20]), "s1_count": len(self.s1)}
        if self.example is not None and self.hit is not None:
            out["example_rng"] = list(self.example.values)
            out["hit"] = Hit(self.choice, self.hit).to_dict()
        return out


def _bits(flags: Iterable[bool]) -> int:
    """An int with bit i set where flags[i] is true."""
    return int("".join("1" if f else "0" for f in flags)[::-1] or "0", 2)


def _repeat(rests: set[int], span: int) -> int:
    """The s1 whose remainder by span is in rests, as bits."""
    if not rests:
        return 0
    pattern = "".join("1" if r in rests else "0" for r in range(span))
    return int((pattern * (SEEDS // span + 1))[:SEEDS][::-1], 2)


@lru_cache(maxsize=16)
def _settled_bits(frames: int) -> int:
    values = _rng.settled(1, frames)
    return _bits(s in values for s in range(SEEDS))


def _ones(bits: int) -> Iterator[int]:
    while bits:
        low = bits & -bits
        yield low.bit_length() - 1
        bits ^= low


def solve(at_bat: HitInputs, goal: Goal, *, at_play: int = 300, settled: int = 50,
          examples: int = 200, **which) -> list[Solution]:
    """The swings that can make the goal and the random numbers each needs, likeliest first.

    at_play: RNG3 at contact, the frames since the pitch was set up. It shifts the draw, so the
    answer is for that contact frame.
    settled: how many frames before contact nothing draws, which decides the numbers that can come
    up at all (rng.settled). From a pitch's release to contact is 30 to 60 frames; a human pitcher's
    whole windup counts too, about 120 frames or more.
    """
    base = 512      # room for the draw's negative offsets
    length = SEEDS + base + 0x7FFF // 2 + at_play
    can_1 = _settled_bits(settled)
    everything = len(_rng.settled(1, 0)) * SEEDS
    possible = len(_rng.settled(1, settled)) * len(_rng.settled(2, settled))
    vertical_bits: dict[tuple, tuple[int, int]] = {}
    level, upright = replace(goal, vertical=None), replace(goal, horizontal=None)
    out = []
    for made, swings in grouped(at_bat, goal, **which).items():
        key = (made.weights, made.zones)
        if key not in vertical_bits:
            # Which drawn s1 give a good vertical angle, kept apart by which way the ball folds
            good: dict[int, bool] = {}
            straight, over = [], []
            for drawn in range(-base, length - base):
                v = made.vertical(drawn)
                if v not in good:
                    good[v] = upright.angles_ok(0, fold(0, v)[1])
                folds = not _FOLD_DOWN <= v <= _FOLD_UP
                straight.append(good[v] and not folds)
                over.append(good[v] and folds)
            vertical_bits[key] = _bits(straight), _bits(over)
        total = sum(made.weights) if made.weights is not None else 0
        by_angle: dict[int, list[int]] = {}
        for rest in range(max(made.span, 1)):
            by_angle.setdefault(made.horizontal(rest), []).append(rest)
        for choice in _spread(swings, goal):
            masks = []
            for turned, ok in zip((0, 0x800), vertical_bits[key]):
                rests = set()
                if ok:
                    for angle, these in by_angle.items():
                        final = (angle + turned) % 0x1000
                        if level.angles_ok(final, 0) and _power_ok(at_bat, choice, final, goal):
                            rests.update(these)
                masks.append((_repeat(rests, max(made.span, 1)), ok))
            if not any(mask for mask, _ in masks):
                continue

            def pairs(limit_to: int | None, frames: int) -> tuple[int, list[tuple[int, int]]]:
                count, found = 0, []
                offsets = (_rng._offsets(total, at_play, frames) if total > 1
                           else ((0, len(_rng.settled(2, frames))),))
                for shift, times in offsets:
                    for mask, ok in masks:
                        both = mask & (ok >> (base + shift))
                        if limit_to is not None:
                            both &= limit_to
                        if both:
                            count += both.bit_count() * times
                            found.append((shift, both))
                return count, found

            n_all, _ = pairs(None, 0)
            if not n_all:
                continue
            n_can, found = pairs(can_1, settled)
            example, hit = _check(at_bat, choice, goal, found, total, at_play, settled, examples)
            s1s = tuple(_ones(masks[0][0] | masks[1][0]))
            out.append(Solution(choice, made, s1s, n_all / everything, n_can / possible,
                                example, hit))
    out.sort(key=lambda s: (not s.reachable, -s.reachable_share, -s.share))
    return out


def _spread(swings: list[Choice], goal: Goal) -> list[Choice]:
    """Where on the bat only changes the power and curve, so if the goal leaves those free the
    aim nearest the centre stands for the rest."""
    if any(v is not None for v in (goal.power, goal.distance, goal.hang_frames, goal.height,
                                   goal.land_near, goal.fair, goal.outcome)):
        return swings
    best: dict[tuple, Choice] = {}
    for c in swings:
        key = (c.kind, c.contact_frame, c.direction, c.stick)
        if key not in best or abs(c.aim - 100) < abs(best[key].aim - 100):
            best[key] = c
    return list(best.values())


def _power_ok(at_bat: HitInputs, choice: Choice, horizontal: int, goal: Goal) -> bool:
    if goal.power is None:
        return True
    sim = _Simulation(inputs_for(at_bat, choice))
    sim._contact_type()
    sim.horizontal_angle = horizontal
    sim._power()
    return goal.power[0] <= sim.power <= goal.power[1]


def _check(at_bat, choice, goal, found, total, at_play, settled, tries):
    """Numbers from `found` that can come up and that pyrio agrees give the goal."""
    if not found:
        return None, None
    by_shift: dict[int, int] = {}
    for s2 in _rng.settled(2, settled):
        by_shift.setdefault(_rng.draw_offset(s2, at_play, total) if total > 1 else 0, s2)
    each = max(1, tries // len(found))
    for shift, both in found:
        for n, s1 in enumerate(_ones(both)):
            if n >= each:
                break
            state = Rng(s1, by_shift[shift], at_play)
            hit = simulate_hit(inputs_for(at_bat, choice, state))
            if goal.matches(hit):
                return state, hit
            tries -= 1
            if tries <= 0:
                return None, None
    return None, None
