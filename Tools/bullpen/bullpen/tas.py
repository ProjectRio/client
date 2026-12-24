"""Finds inputs for a wanted play, by reading the random numbers ahead instead of waiting for them.

Batting (find_hit): a batter can't change a pitch's random numbers, but can pick from every swing at
them, and can ask for other numbers by pausing before the pitch: closing the pause menu sets the
pitch up again with new seeds, so each length of pause is another roll. scout() plays a pitch
once from a save state, untouched, to learn its contact frame's numbers; hits.menu() then has every
hit of that pitch without playing any of them.

Pitching (find_pitch, get_out): a CPU batter draws its choices from the same seeds at set moments: its
plan as the pitch is set up, where it expects the ball late in the windup, then its swing frame and
stick, whether it reads the pitch, and whether it swings at all while the ball is in the air. A
human pitcher draws nothing, but picks when those moments come and what they are asked about, by
waiting, moving on the mound, and the pitch and curve. Those are tried from save states.

Everything found is played once more from a fresh boot, so the plan replays (play.play_plan).

    python -m bullpen.tas menu  --batter Mario --pitcher Bowser --rng 9282 2946 300
    python -m bullpen.tas solve --batter Mario --pitcher Bowser --horizontal 20 --vertical 25 --power 130
    python -m bullpen.tas hit   --hud hud.json --goal '{"outcome": "home_run"}'
    python -m bullpen.tas out   --hud hud.json --want strikeout
"""

from __future__ import annotations

import argparse
import itertools
import json
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Callable, Iterable

from pyrio import Character, ChargeType, Hand, PitchType, Stadium, SwingType
from pyrio.sim import HitInputs, HitOverrides, HitResult, simulate_hit

from . import batting, hits, msb, play
from .batting import G_BALL, Forecast
from .client import Bullpen, BullpenError
from .hits import Goal, Hit
from .msb import A, cond
from .rng import Rng, read_rng

WEAK = Goal(power=(0, 125), distance=(0, 35), fair=True)
"""A ball an infielder should have. Most CPU hits have a power of 125 to 135."""
PAUSES: tuple[int | None, ...] = (None, *range(60, 180))
"""Pause lengths find_hit tries (play.pause frames); None is no pause. The menu takes about 60
frames to open, and doesn't close before that."""


# ---- Looking ahead ----

def scout(pen: Bullpen, state: Path | None = None,
          throw: Callable[[Bullpen], Any] | None = None) -> Forecast:
    """The forecast of the next pitch from before its windup: plays it from a save state with no
    swing, then puts the game back. The same pitch comes again if the batter only swings, bunts or
    walks the box, and the pitcher does the same.

    throw: throws the pitch for a human pitcher, up to the release (batting.pitch, say).
    Loading a state confuses the stat tracker, so don't scout in a run whose stat file you want:
    find the plan here, then replay it from a fresh boot."""
    with tempfile.TemporaryDirectory(prefix="bullpen-scout-") as tmp:
        path = state or Path(tmp) / "scout.sav"
        if state is None:
            pen.save_state(path)
        try:
            return _look(pen, throw)
        finally:
            pen.load_state(path)


def _look(pen: Bullpen, throw: Callable[[Bullpen], Any] | None) -> Forecast:
    """Plays the pitch up to the frame the ball crosses the batter. Doesn't rewind."""
    before = batting.read_batter(pen)
    windup = None
    if throw is not None:
        throw(pen)
    else:
        if not pen.read(A.PitcherAIInd_Current):
            raise BullpenError("a controller pitches: say how with throw=")
        if not msb.wait_for_windup(pen).get("matched"):
            raise BullpenError("the pitcher never started the windup")
        windup = pen.status()["frame"]
        if not msb.wait_for_release(pen).get("matched"):
            raise BullpenError("the pitch was never released")
    released = pen.status()["frame"]
    pitch = batting.read_pitch(pen)
    path = [pitch.ball]
    z = before.box[2]
    for _ in range(300):
        pen.run(frames=1)
        ball = batting.read_pitch(pen).ball
        path.append(ball)
        if ball[2] <= z < path[-2][2]:
            break
        if pen.read(A.PitcherActionState) != msb.IN_AIR:
            raise BullpenError("the pitch never reached the batter")
    else:
        raise BullpenError("the pitch never reached the batter")
    frames = pen.status()["frame"] - released
    # calculateIfHitBall: x is taken this way, bug and all
    old = path[max(0, len(path) - 4)]
    part = (ball[2] - z) / (ball[2] - old[2])
    x = (ball[0] - old[0]) * part + old[0]
    sign = 1 if before.right_handed else -1
    at_bat = replace(batting.read_at_bat(pen), ball_x=sign * x)
    kinds: tuple[str, ...] = ("slap",)
    charges: dict[int, tuple[float, float]] = {}
    if windup is not None:
        raw = pen.read_bytes(batting.G_BATTER + 0x70, 4)
        full, down = batting._h(raw, 0), batting._h(raw, 2)
        charged = released - windup + frames - batting.FRAMES_TO_CHARGE + 1
        charges = batting.charges_by_frame(charged, full, down)
        kinds = ("slap", "charge")
    return Forecast(at_bat=at_bat, rng=read_rng(pen), frames=frames, box_x=before.box[0],
                    walk_frames=max(0, frames - 11), kinds=kinds, charges=charges)


@dataclass
class BatterPlan:
    """What a CPU batter has decided for this pitch (g_AiLogic), readable from the moment the pitch
    is set up."""
    swing: str
    """slap, charge, star or take: take won't swing whatever comes."""
    expects: str
    """The pitch type it guesses. A charge pitch or change-up it didn't guess can fool it."""
    bunt: bool
    steal: bool
    taking: bool
    """In flight, after its decision frame: it has decided not to swing."""
    fooled: str
    """From the release: no, early or late."""
    swing_starts: int
    """From the release: the pitch's hang frame it starts to swing on."""


def read_batter_plan(pen: Bullpen) -> BatterPlan:
    if not pen.read(A.BatterAIInd_Current):
        raise BullpenError("a controller bats this pitch, not the CPU")
    ai = pen.read_bytes(msb.G_AILOGIC, 0xBC)
    return BatterPlan(
        swing={0: "slap", 1: "charge", 2: "star", 3: "take"}.get(ai[0x56], str(ai[0x56])),
        expects=batting.PITCH_KIND.get(ai[0x5E], str(ai[0x5E])), bunt=ai[0x58] == 1,
        steal=bool(ai[0x75]), taking=bool(ai[0x64]),
        fooled={0: "no", 1: "early", 2: "late"}.get(ai[0x5F], str(ai[0x5F])),
        swing_starts=ai[0x63])


# ---- Searching ----

class Lab:
    """Several emulators held at the same pitch, to try things from it in parallel. They load save
    states, so their stat files are no use."""

    # Each emulator takes several hundred MB, so on a PC short of memory ask for fewer workers

    def __init__(self, hud: str, prefix: Iterable[dict] = (), *, workers: int | None = None,
                 binary: Path | None = None, port: int = 0):
        self.hud, self.prefix, self.port = str(hud), list(prefix), port
        self.pens: list[Bullpen] = []
        self.states: list[Path] = []
        self._tmp = tempfile.TemporaryDirectory(prefix="bullpen-lab-")
        for w in range(workers or play.default_workers()):
            pen = Bullpen(hud=self.hud)
            if binary:
                pen.binary = Path(binary)
            self.pens.append(pen)
            self.states.append(Path(self._tmp.name) / f"{w}.sav")

    def __enter__(self) -> Lab:
        def boot(w: int) -> None:
            self.pens[w].start()
            play.play_plan(self.pens[w], self.prefix, self.port)
            self._hold(w)
        try:
            self._each(boot)
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        for pen in self.pens:
            pen.close()
            pen.remove_user_dir()
        self._tmp.cleanup()

    def _each(self, work: Callable[[int], Any]) -> list:
        with ThreadPoolExecutor(len(self.pens)) as pool:
            return [f.result() for f in [pool.submit(work, w) for w in range(len(self.pens))]]

    def _hold(self, w: int) -> None:
        # Before wait_for_pitch_ready, which runs a frame even when the pitcher is ready: play_step
        # calls it too, and a try has to run the same frames as the replay
        if play.game_over(self.pens[w]):
            raise BullpenError("no pitch to search from: the game is over")
        self.pens[w].save_state(self.states[w])

    def back(self, w: int) -> Bullpen:
        """The emulator, as play_step would find it. Wait for the pitch to be ready next."""
        self.pens[w].pad_clear()
        self.pens[w].load_state(self.states[w])
        return self.pens[w]

    def first(self, candidates: Iterable, attempt: Callable[[Bullpen, Any], Any]) -> tuple | None:
        """(candidate, result) for the earliest candidate whose attempt(pen, candidate) isn't
        None. An attempt that raises BullpenError counts as None."""
        todo = list(candidates)
        found: dict[int, Any] = {}
        errors: list[str] = []
        lock = threading.Lock()
        upcoming = iter(range(len(todo)))

        def work(w: int) -> None:
            while True:
                with lock:
                    i = next(upcoming, None)
                    if i is None or (found and i > min(found)):
                        return
                try:
                    result = attempt(self.back(w), todo[i])
                except BullpenError as err:
                    if self.pens[w].proc is None or self.pens[w].proc.poll() is not None:
                        raise
                    with lock:
                        errors.append(str(err))
                    continue
                if result is not None:
                    with lock:
                        found[i] = result
        self._each(work)
        if not found and todo and len(errors) == len(todo):
            raise BullpenError(f"every try failed, the first with: {errors[0]}")
        return (todo[min(found)], found[min(found)]) if found else None

    def advance(self, step: dict) -> dict:
        """Play a step in every emulator and hold them at the pitch after it."""
        def work(w: int) -> dict:
            outcome = play.play_step(self.back(w), step, self.port)
            if not outcome["game_over"]:
                self._hold(w)
            return outcome
        self.prefix.append(step)
        return self._each(work)[0]


def _replay(hud: str, plan: list[dict], binary: Path | None, port: int) -> list[dict]:
    pen = Bullpen(hud=str(hud))
    if binary:
        pen.binary = Path(binary)
    try:
        with pen:
            return play.play_plan(pen, plan, port)
    finally:
        pen.remove_user_dir()


def find_hit(hud: str, goal: Goal | dict, prefix: Iterable[dict] = (), *,
             pauses: Iterable[int | None] = PAUSES, kinds: Iterable[str] = ("slap", "charge"),
             middle: bool = False, workers: int | None = None, binary: Path | None = None,
             port: int = 0, log: Callable[[str], Any] = lambda line: None) -> tuple[dict, dict]:
    """A step that gives the human batter this hit on the pitch after `prefix`, against a CPU
    pitcher, and what came of it from a fresh boot.

    Each pause length is scouted once and all its hits are worked out, so one try here covers
    every swing. The step is a play_step "hit", with "pause" if it needs one."""
    goal = Goal.parse(goal) if isinstance(goal, dict) else goal
    prefix, kinds = list(prefix), tuple(kinds)
    left = list(pauses)

    def attempt(pen: Bullpen, pause: int | None):
        msb.wait_for_pitch_ready(pen)
        if not pen.read(A.PitcherAIInd_Current):
            raise BullpenError("a controller pitches: use hits.find_waits with scout(throw=...)")
        step: dict = {"do": "hit"}
        if pause is not None:
            step.update(pause=True, pause_frames=pause)
            play.pause(pen, port, frames=pause)
            msb.wait_for_pitch_ready(pen)
        if middle:
            step["middle"] = True
            pen.write(A.AIPitchDownTheMiddle, 1)
        coming = _look(pen, None)
        found = coming.menu(goal, limit=4 if goal.outcome else None, kinds=[k for k in kinds if k == "star" or k in coming.kinds])
        if not found:
            log(f"pause {pause}: no such hit from RNG {coming.rng.values}")
            return None
        hit = batting.pick(found, goal)
        log(f"pause {pause}: {hit.choice} should land {hit.result.distance:.1f} away")
        step["swing"] = coming.swing_args(hit)
        return step, hit

    with Lab(hud, prefix, workers=workers, binary=binary, port=port) as lab:
        while left:
            got = lab.first(left, attempt)
            if got is None:
                break
            pause, (step, hit) = got
            outcome = _replay(hud, prefix + [step], binary, port)[-1]
            made = outcome.get("hit", {}).get("swing", {})
            if made.get("contact") and _made(hit, goal, made, outcome):
                outcome["expected"] = hit.to_dict()
                return step, outcome
            log(f"pause {pause}: from a fresh boot the swing gave {made or outcome['after']}")
            left = left[left.index(pause) + 1:]
    raise BullpenError("no pause length gave a pitch with that hit")


def _made(hit: Hit, goal: Goal, made: dict, outcome: dict) -> bool:
    """Whether the game's own record of the contact meets the goal."""
    if goal.outcome == "home_run" and "HOME_RUN" not in outcome["at_bat_results"]:
        return False
    flown = fly(hit.result.inputs, made["horizontal_angle"], made["vertical_angle"],
                made["horizontal_power"], made["contact_absolute"])
    return goal.matches(flown) if goal.outcome is None else replace(goal, outcome=None).matches(flown)


def fly(inputs: HitInputs, horizontal: int, vertical: int, power: int, absolute: float) -> HitResult:
    """The flight of a contact the game recorded."""
    across = hits.offset(inputs.batter, absolute)
    right = inputs.batting_hand is Hand.RIGHT
    return simulate_hit(replace(
        inputs, batter_x=inputs.ball_x - (across if right else -across), overrides=HitOverrides(
            horizontal_angle=horizontal, vertical_angle=vertical, power=power)))


@dataclass
class Pitched:
    """What a CPU batter did with a pitch."""
    result: str
    """called strike, swinging strike, ball, foul, in play or hit by pitch."""
    contact: str | None = None
    power: int | None = None
    distance: float | None = None
    horizontal: float | None = None
    vertical: float | None = None
    weak: bool = False
    """In play and within the goal given for weak."""


def watch_pitch(pen: Bullpen, step: dict, port: int = 0, weak: Goal = WEAK) -> Pitched:
    """Throw a step's pitch to a CPU batter and see what it does, up to contact or the call."""
    if not msb.wait_for_pitch_ready(pen)["matched"]:
        raise BullpenError("the pitcher never got ready for the next pitch")
    play.throw(pen, step, port)
    pen.run(until=[cond(A.ContactMade, 1), cond(A.PitcherActionState, msb.IN_AIR, "!=")], frames=600)
    b = batting.read_batter(pen)
    if b.contact:
        up, across, power = (pen.read(G_BALL + o, type="s16") for o in (0x1B9A, 0x1B9C, 0x1B9E))
        base = replace(batting.read_at_bat(pen), ball_x=b.contact_pos[0],
                       swing=SwingType.CHARGE if b.swing_kind == "charge" else
                       SwingType.BUNT if b.swing_kind == "bunt" else SwingType.SLAP)
        flown = fly(base, across, up, power, b.contact_absolute)
        fair = hits.is_fair(flown)
        return Pitched("in play" if fair else "foul", b.contact_type, power,
                       round(flown.distance, 1), round(flown.horizontal_angle_deg, 1),
                       round(hits._signed(flown.vertical_angle) / hits.UNITS, 1),
                       weak=fair and weak.matches(flown))
    if pen.read(A.PitcherActionState) == 7:
        return Pitched("hit by pitch")
    pen.run(frames=5)
    swung = bool(pen.read(batting.G_BATTER + 0x99))
    strike = bool(pen.read(batting.G_PITCHER + 0x157) or pen.read(batting.G_PITCHER + 0x156))
    return Pitched("swinging strike" if swung else "called strike" if strike else "ball")


def pitches(kinds: Iterable[str] = ("curve", "change-up", "slider", "perfect"),
            curves: Iterable[str | None] = (None, "left", "right"),
            waits: Iterable[int] = range(0, 60, 3), mounds: Iterable[int] = (0, -8, 8, -20, 20)) -> list[dict]:
    """Pitches to try, as play_step steps, the shortest waits first. 20 frames
    reach the end of the mound. Only a curve ball bends, and one held the whole way is usually a
    ball, so those come last."""
    out = []
    for wait, mound, kind, curve in itertools.product(waits, mounds, kinds, curves):
        if curve and kind != "curve":
            continue
        step: dict = {"do": "take", "pitch": kind}
        for name, value in (("curve", curve), ("wait", wait), ("mound", mound)):
            if value:
                step[name] = value
        out.append(step)
    return sorted(out, key=lambda step: "curve" in step)


def _is_strike(got: Pitched, strikes: int) -> bool:
    return got.result in ("called strike", "swinging strike") or (
        got.result == "foul" and strikes < 2)


def get_out(hud: str, want: str = "strikeout", prefix: Iterable[dict] = (), *,
            candidates: list[dict] | None = None, weak: Goal = WEAK, max_pitches: int = 12,
            workers: int | None = None, binary: Path | None = None, port: int = 0,
            log: Callable[[str], Any] = lambda line: None) -> tuple[list[dict], list[dict]]:
    """Steps that get the CPU batter after `prefix` out, and what each did from a fresh boot. The
    human pitches.

    want: "strikeout" (every pitch a strike), or "weak": a ball in play within `weak`, which
    GoodFielder then turned into an out. GoodFielder needs pyrio 1.2.
    """
    if want not in ("strikeout", "weak"):
        raise BullpenError(f"want is strikeout or weak, not {want}")
    if want == "weak":
        try:
            from pyrio.geometry import find_catch  # noqa: F401
        except ImportError:
            raise BullpenError("fielding a weak hit (fielding.GoodFielder) needs pyrio 1.2's "
                               "geometry.find_catch, and this pyrio doesn't have it") from None
    prefix, steps = list(prefix), []
    tries = candidates if candidates is not None else pitches()

    with Lab(hud, prefix, workers=workers, binary=binary, port=port) as lab:
        pen = lab.pens[0]
        msb.wait_for_pitch_ready(pen)
        if pen.read(A.PitcherAIInd_Current) or not pen.read(A.BatterAIInd_Current):
            raise BullpenError("get_out needs a human pitcher and a CPU batter")
        if want == "weak":
            def attempt(pen: Bullpen, step: dict):
                seen = watch_pitch(pen, step, port, weak)
                log(f"{step}: {seen}")
                if not seen.weak:
                    return None
                step = {**step, "field": {"throw_to": "FIRST"}}
                w = lab.pens.index(pen)
                outcome = play.play_step(lab.back(w), step, port)
                return step if _was_out(outcome) else None
            got = lab.first(tries, attempt)
            if got is None:
                raise BullpenError("no pitch tried gave a weak hit that was fielded for an out")
            steps.append(got[1])
            log(f"{got[1]}: a weak hit, fielded")
        else:
            for _ in range(max_pitches):
                strikes = pen.read(A.Strikes)

                def attempt(pen: Bullpen, step: dict, strikes: int = strikes):
                    outs = pen.read(A.Outs)
                    got = watch_pitch(pen, step, port, weak)
                    if not _is_strike(got, strikes):
                        return None
                    if got.result == "foul":   # it can still be caught, which isn't a strikeout
                        msb.wait_for_pitch_over(pen)
                        if pen.read(A.Outs) != outs:
                            return None
                    return got
                got = lab.first(tries, attempt)
                if got is None:
                    raise BullpenError(f"no pitch tried got strike {strikes + 1}")
                steps.append(got[0])
                outcome = lab.advance(got[0])
                log(f"{got[0]}: {got[1].result}, {outcome['after']}")
                if "STRIKEOUT" in outcome["at_bat_results"] or outcome["game_over"]:
                    break
            else:
                raise BullpenError(f"no strikeout in {max_pitches} pitches")
    outcomes = _replay(hud, prefix + steps, binary, port)[len(prefix):]
    ended = "STRIKEOUT" in outcomes[-1]["at_bat_results"] if want == "strikeout" else _was_out(outcomes[-1])
    if not ended:
        raise BullpenError(f"the plan found didn't replay from a fresh boot: {steps}, which "
                           f"gave {[(o['after'], o['at_bat_results']) for o in outcomes]}")
    return steps, outcomes


def _was_out(outcome: dict) -> bool:
    return bool({"OUT", "CAUGHT", "CAUGHT_LINE_DRIVE"} & set(outcome["at_bat_results"]))


# ---- Command line ----

def _at_bat(args) -> HitInputs:
    batter = Character.parse(args.batter)
    charge = {"slider": ChargeType.SLIDER, "perfect": ChargeType.PERFECT}.get(args.pitch)
    hand = batter.attributes.batting_stance if args.hand is None else Hand[args.hand.upper()]
    return HitInputs(
        batter=batter, pitcher=Character.parse(args.pitcher), charge_type=charge,
        pitch_type=PitchType.CHARGE if charge else
        PitchType.CHANGE_UP if args.pitch == "change-up" else PitchType.CURVE,
        swing=SwingType.SLAP, batting_hand=Hand(int(hand)), batter_x=0.0, ball_x=0.0,
        charge_power_up=1.0, charge_power_down=1.0, stars=args.stars, is_captain=args.captain,
        chemistry_links_on_base=args.chemistry, batter_is_superstar=args.superstar,
        stadium=Stadium.parse(args.stadium))


def _line(h: dict) -> str:
    s = hits.Choice(**h["swing"])
    return (f"{str(s):<42} {h['contact']:<14} h {h['horizontal']:>6} v {h['vertical']:>6} "
            f"power {h['power']:>3} lands {h['distance']:>5} in {h['hang_frames']} frames"
            f"{'' if h['fair'] else ' (foul)'}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m bullpen.tas", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, about in (("menu", "every hit some random numbers allow"),
                        ("solve", "the random numbers a hit needs, and whether they can come up")):
        p = sub.add_parser(name, help=about)
        p.add_argument("--batter", required=True)
        p.add_argument("--pitcher", required=True)
        p.add_argument("--pitch", choices=("curve", "change-up", "slider", "perfect"), default="curve")
        p.add_argument("--hand", choices=("left", "right"))
        p.add_argument("--stars", type=int, default=0)
        p.add_argument("--captain", action="store_true")
        p.add_argument("--superstar", action="store_true")
        p.add_argument("--chemistry", type=int, default=0, help="chemistry links on base, 0-3")
        p.add_argument("--stadium", default="Mario Stadium")
        p.add_argument("--swings", nargs="+", choices=hits.KINDS, default=["slap", "charge"])
        p.add_argument("--goal", type=json.loads, default=None, help="a hits.Goal as JSON")
        p.add_argument("--limit", type=int, default=20)
        p.add_argument("--json", action="store_true")
        if name == "menu":
            p.add_argument("--rng", type=int, nargs=3, required=True, metavar=("RNG1", "RNG2", "RNG3"),
                           help="at contact, as in a stat file")
        else:
            p.add_argument("--horizontal", type=float, help="degrees, 0 up the middle, + to left field")
            p.add_argument("--vertical", type=float, help="degrees above level")
            p.add_argument("--power", type=float)
            p.add_argument("--raw", action="store_true", help="angles as in a stat file, 4096 to a turn")
            p.add_argument("--within", type=float, help="how far off an angle may be (default 1, raw 0)")
            p.add_argument("--power-within", type=float, default=0)
            p.add_argument("--at-play", type=int, default=300, help="RNG3 at contact")
            p.add_argument("--settled", type=int, default=50,
                           help="frames before contact with no draw (release to contact is 30-60)")
    for name, about in (("hit", "find a pause and swing that give a hit"),
                        ("out", "find pitches that get a CPU batter out")):
        p = sub.add_parser(name, help=about)
        p.add_argument("--hud", required=True)
        p.add_argument("--plan", type=Path, help="a JSON list of steps to play first")
        p.add_argument("--workers", type=int)
        if name == "hit":
            p.add_argument("--goal", type=json.loads, required=True, help="a hits.Goal as JSON")
        else:
            p.add_argument("--want", choices=("strikeout", "weak"), default="strikeout")
    args = parser.parse_args(argv)
    if args.cmd in ("menu", "solve"):
        at_bat = _at_bat(args)
        goal = Goal.parse(args.goal) if args.goal else Goal()
    if args.cmd == "menu":
        found = [h.to_dict() for h in hits.menu(at_bat, Rng(*args.rng), goal, kinds=args.swings)]
        print(json.dumps(found, indent=2) if args.json else
              "\n".join([f"{len(found)} different hits"] + [_line(h) for h in found[:args.limit]]))
    elif args.cmd == "solve":
        if any(v is not None for v in (args.horizontal, args.vertical, args.power)):
            make = Goal.raw if args.raw else Goal.near
            within = args.within if args.within is not None else 0 if args.raw else 1
            near = make(args.horizontal, args.vertical, args.power, angle=within,
                        power_by=args.power_within)
            goal = replace(goal, horizontal=near.horizontal, vertical=near.vertical, power=near.power)
        kinds = [k for k in args.swings if k != "bunt"]
        found = [s.to_dict() for s in hits.solve(at_bat, goal, at_play=args.at_play,
                                                 settled=args.settled, kinds=kinds)]
        if args.json:
            print(json.dumps(found, indent=2))
            return
        print(f"{len(found)} swings can make it; {sum(s['reachable'] for s in found)} with numbers "
              f"that can come up")
        for s in found[:args.limit]:
            rng = f"RNG {s['example_rng']}" if s["reachable"] else "can't come up"
            print(f"{str(hits.Choice(**s['swing'])):<42} {s['share_of_reachable_rng']:.3%} of pitches  "
                  f"{rng}")
    else:
        plan = json.loads(args.plan.read_text()) if args.plan else []
        if args.cmd == "hit":
            step, outcome = find_hit(args.hud, args.goal, plan, workers=args.workers)
            print(json.dumps({"plan": plan + [step], "outcome": outcome}, indent=2, default=str))
        else:
            steps, outcomes = get_out(args.hud, args.want, plan, workers=args.workers)
            print(json.dumps({"plan": plan + steps, "outcomes": outcomes}, indent=2, default=str))


if __name__ == "__main__":
    main()
