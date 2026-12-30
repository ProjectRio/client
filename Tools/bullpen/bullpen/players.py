"""Programs that play: each has a controller, looks at the game and says what to hold.

    class Mine(Player):
        def act(self, now):                     # an observe.Look
            if now.phase == "ready" and not self.at_bat(now):
                return {"buttons": ["A"]}       # held until it's asked again; None is nothing

It's asked again every frame of a pitch or a live ball, and every few frames while the pitcher stands ready.
env.py plays them against each other, or against a program that's learning.

Solid plays the whole game by simple rules: it pitches, picks what to swing at, fields, throws to where there's
an out and takes the extra base. It isn't the game's CPU, and it only knows what's on the field.
"""

from __future__ import annotations

import math
import random
from typing import Any

from . import batting, msb
from .fielding import Fielder, Frame, GoodFielder, stick_toward
from .observe import Look, Runner

# Where the bases are, as runners head for them (InMemRunnerType.nextBaseCoordinates); 4 is home
BASES = {1: (18.8, 19.4), 2: (0.0, 38.7), 3: (-18.5, 19.3), 4: (0.0, 0.0)}
BASELINE_FRAMES = 190       # about what a runner takes from a standing start
# A throw, measured: frames from the press to the ball leaving the hand, and how far it goes a frame after that
THROW_WINDUP, THROW_SPEED = 25, 0.62


class Player:
    """Holds nothing. Give it a port, and write act()."""

    def __init__(self, port: int):
        self.port = port
        self.rng = random.Random(port)

    def reset(self, seed: int | None = None) -> None:
        """A new game or a new try is starting: forget the last."""
        self.rng = random.Random(f"{seed}/{self.port}")

    def at_bat(self, now: Look) -> bool:
        return now.batting == self.port

    def act(self, now: Look) -> dict | None:
        return None


class Random(Player):
    """Holds anything from a list of pads, each for a few frames."""

    def __init__(self, port: int, moves: list[dict | None] | None = None, frames: tuple[int, int] = (2, 30)):
        super().__init__(port)
        from .search import FIELDING, RUNNING
        self.moves, self.frames = moves or FIELDING + RUNNING, frames
        self._held: dict | None = None
        self._until = -1

    def reset(self, seed: int | None = None) -> None:
        super().reset(seed)
        self._until = -1

    def act(self, now: Look) -> dict | None:
        if now.frame >= self._until:
            self._held, self._until = self.rng.choice(self.moves), now.frame + self.rng.randint(*self.frames)
        return self._held


class _Seat:
    """What a trace_play driver takes for the emulator: it reads the Look and keeps the pad."""

    def __init__(self, now: Look):
        self.now, self.read, self.read_bytes, self.pad_set = now, now.read, now.read_bytes, None

    def pad(self, port: int, buttons: list[str] | None = None, stick: Any = None, cstick: Any = None) -> None:
        self.pad_set = {"buttons": buttons or [], "stick": stick}


class Solid(Player):
    """Plays both sides of the game by rules.

    pitches: what it throws, from batting.PITCH_KINDS' curve, change-up, slider and perfect; "curve" bends either way.
    timing: how far off its swings are, in frames (a standard deviation): 0 always meets the ball square on.
    aim: likewise how far it stands from dead centre, in points of contact quality, where 100 is the edge of its reach.
    charge: how often it swings with a charge. eye: how often it lets a ball outside the zone go by.
    nerve: how many frames too late it may expect to be and still take an extra base."""

    def __init__(self, port: int, *, pitches: tuple[str, ...] = ("curve", "curve", "change-up", "slider", "perfect"),
                 timing: float = 1.2, aim: float = 25, charge: float = 0.25, eye: float = 0.8,
                 nerve: float = 40):
        super().__init__(port)
        self.pitches, self.timing, self.aim, self.charge, self.eye = pitches, timing, aim, charge, eye
        self.nerve = nerve
        self._new_pitch()

    def reset(self, seed: int | None = None) -> None:
        super().reset(seed)
        self._new_pitch()

    def _new_pitch(self) -> None:
        rng = self.rng
        self._kind = rng.choice(self.pitches)
        self._bend = rng.choice(("LEFT", "RIGHT", None))
        self._walk = rng.choice(("LEFT", "RIGHT", None))
        self._pause = rng.randint(10, 50)
        self._since: int | None = None
        self._charging = rng.random() < self.charge
        self._contact = min(9, max(3, round(rng.gauss(batting.CPU_CONTACT_FRAME, self.timing))))
        self._spot = min(190, max(10, rng.gauss(100, self.aim)))
        self._side = rng.choice(("LEFT", "RIGHT", None, None))
        self._lets_go = rng.random() < self.eye
        self._swung = False
        self._fielder: GoodFielder | None = None
        self._pressed = -100
        self._fresh = True

    def act(self, now: Look) -> dict | None:
        if now.phase in ("between", "over"):
            return None
        if now.phase == "ready" and not self._fresh:
            self._new_pitch()
        if now.phase != "ready":
            self._fresh = False
        if now.phase == "live":
            return self.run(now) if self.at_bat(now) else self.field(now)
        return self.bat(now) if self.at_bat(now) else self.pitch(now)

    # ---- The mound

    def pitch(self, now: Look) -> dict | None:
        p = now.pitch
        buttons = ["A"] + (["DOWN"] if self._kind == "change-up" else [])
        held = self._kind in ("slider", "perfect")
        if now.phase == "ready":
            if self._since is None:
                self._since = now.frame
            waited = now.frame - self._since - self._pause
            if waited < 0:
                return {"buttons": [self._walk] if self._walk else []}
            # A press during the new batter's walk-up is ignored, so let go now and then
            return {"buttons": buttons} if waited % 36 < (30 if held else 4) else None
        if now.phase == "windup":
            if not held or not p.windup_left:
                return None
            charged = p.charge_state == "over-charged" and now.read(msb.G_PITCHER + 0x160) == 0
            let_go = charged and (self._kind == "slider" or p.windup_left <= batting.PERFECT_WINDOW - 4)
            held_on = p.charge_state in ("none", "over-charged") and not let_go
            return {"buttons": ["A"]} if held_on else None
        return {"buttons": [self._bend]} if self._bend and self._kind == "curve" else None

    # ---- The plate

    def bat(self, now: Look) -> dict | None:
        if now.phase == "ready":
            return None
        hold = ["A"] if self._charging else []
        if now.phase == "windup":
            return {"buttons": hold}
        b, p = now.batter, now.pitch
        if self._swung or b.swinging:
            return {"buttons": [self._side] if self._side else []}
        would_be = batting.frame_if_now(p, now.input_delay)
        left, right = sorted(now.read(msb.G_PITCHER + 0x7C, type="f32", count=2))
        inside = left - 0.1 <= p.predicted_x <= right + 0.1
        if would_be <= self._contact:
            if would_be < 2 or not inside and self._lets_go:
                return {"buttons": hold}
            self._swung = True
            return {"buttons": [] if self._charging else ["A"]}
        return {"buttons": hold + batting.box_step(b, p, self._spot)}

    # ---- The field

    def field(self, now: Look) -> dict | None:
        ball = now.ball
        if ball.state == "HELD" and 0 <= ball.fielder_with_ball < 9:
            return self._throw(now, now.fielders[ball.fielder_with_ball])
        frame = Frame(frame=ball.frames_since_hit, ball=ball, fielders=now.fielders)
        seat = _Seat(now)
        if self._fielder is None:
            self._fielder = GoodFielder(self.port, throw_to=None)
            self._fielder.start(seat, frame)
        self._fielder.step(seat, frame)
        return seat.pad_set

    def _throw(self, now: Look, me: Fielder) -> dict | None:
        """Hold the ball where it gets an out: the furthest base a runner can be beaten to."""
        if now.frame - self._pressed < 6:       # a press only counts after a release
            return None
        plays = []
        for r in now.runners:
            if r.out != "NONE" or r.base >= 4:
                continue
            back = now.ball.contact_result == "CAUGHT" and r.along - r.started_on > 0.1 and r.started_on
            if back:        # has to touch the base they left
                base, time = r.started_on, (r.along - r.started_on) * BASELINE_FRAMES
            elif r.direction == "forward":
                base, time = min(r.base + 1, 4), r.frames_to_next
            else:
                continue
            far = math.dist(BASES[base], (me.pos[0], me.pos[2]))
            by_hand = far / 0.2
            thrown = THROW_WINDUP + far / THROW_SPEED
            if min(by_hand, thrown) < time:
                plays.append((base, by_hand < thrown + 10))
        if not plays:
            return None
        base, carry = max(plays)
        x, z = BASES[base]
        toward = stick_toward(x - me.pos[0], z - me.pos[2])
        if carry:
            return {"stick": toward, "buttons": ["B"] if now.frame % 2 else []}
        self._pressed = now.frame
        way = {1: (255, 128), 2: (128, 255), 3: (0, 128), 4: (128, 0)}[base]
        return {"buttons": ["A"], "stick": way}

    # ---- The bases

    def run(self, now: Look) -> dict | None:
        """The game sends the runners off a hit by itself; this holds them on a fly, takes the extra base, and ends
        standoffs."""
        if now.frame - self._pressed < 10:
            return None
        ball = now.ball
        on = [r for r in now.runners if r.out == "NONE" and r.base < 4]
        if ball.contact_result in ("IN_AIR", "CAUGHT") and any(
                r.started_on and r.direction == "forward" and r.along - r.started_on > 0.15 for r in on) and (
                now.state.outs < 2):
            self._pressed = now.frame
            return {"buttons": ["X"]}
        stuck = ball.state == "HELD" and any(
            r.direction == "stopped" and 0.1 < r.along % 1 < 0.9 for r in on)
        if stuck or (ball.contact_result in ("LANDED", "FIELDED") and ball.state in ("HIT", "LOOSE") and on
                     and all(self._makes_it(now, r, self.nerve) for r in on)):
            self._pressed = now.frame
            return {"buttons": ["Y"]}
        return None

    @staticmethod
    def _makes_it(now: Look, r: Runner, nerve: float) -> bool:
        ball = now.ball.pos
        # One base more than the runner is already going for
        going = r.direction == "forward"
        base = min(r.base + (2 if going else 1), 4)
        time = (r.frames_to_next if going and r.base < 3 else 0) + BASELINE_FRAMES if base > r.base + going else r.frames_to_next
        reach = min(math.dist((f.pos[0], f.pos[2]), (ball[0], ball[2])) for f in now.fielders) / 0.2
        return time < nerve + reach + THROW_WINDUP + math.dist(BASES[base], (ball[0], ball[2])) / THROW_SPEED
