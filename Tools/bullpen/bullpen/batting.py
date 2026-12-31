"""Swing timing: pick the swing frame the bat meets the ball on, and where it meets it.

How the game decides a swing (mssb-dtk src/game/batting/batter.c):
- A swing starts on the frame A is pressed (a slap) or let go after charging (a charge), and
  framesSinceStartOfSwing counts 1, 2, ... from then.
- Contact can only happen on the frame the ball crosses the batter's z (boxPosition.z), and only if
  that frame of the swing is a hittable one (hittableFrameInd): swing frames 2-10 for a slap, 3-9
  for a charge. It also needs the ball within batContactRange of the batter, along x.
- The swing frame at contact (the stat file's "Frame of Swing Upon Contact") picks the horizontal
  angle range (BattingAngleRanges[stick][charge][frame]): early frames pull the ball, late ones go
  the other way. The stick (or D-pad) left/right at contact is the pull/push input.
- Where the ball crosses relative to the batter (hitContactPos.x - boxPosition.x, mirrored for a
  left-handed batter) makes contactQualityAbsolute: 100 dead centre, 0 at the near edge of the
  batter's reach and 200 at the far edge. The thresholds from the batter's contact size turn that
  into sour, nice or perfect.
- The game's own predictor: g_Pitcher.framesUntilBallReachesBatterZ, updated every frame. The CPU
  batter starts its swing so contact lands on swing frame 6 (swingSoundFrame[...][1]).

- The angles come from the random numbers of the contact frame (rng.py). Nothing a batter does
  changes them, so from the release on forecast() knows them, hits.menu() lists every hit they
  allow, and swing_for() makes the one you want.

So swing() watches the pitch every frame after release, moves the batter in the box toward where
the ball will cross (if asked to aim), and presses on the frame that puts contact on the swing frame
you ask for.
"""

from __future__ import annotations

import struct
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from typing import Callable

from . import hits, msb
from .client import Bullpen, BullpenError
from .msb import G_BATTER, G_PITCHER, A, cond

from .hits import Goal, Hit
from .rng import Rng, read_rng

from pyrio import Character, ChargeType, Hand, PitchType, Stadium, SwingType
from pyrio.sim import HitInputs, Mod

G_BALL = msb.REL_BSS + 0x2FA58
PITCH_TYPE = 0x80890B21         # 0 curve, 1 charge, 2 change-up (MSB_StatTracker.h aAB_PitchType)
CHARGE_PITCH_TYPE = 0x80890B1F  # 1 captain star charge, 2 slider, 3 perfect

# gameplay_tables.c
HITTABLE_FRAMES = {"slap": range(2, 11), "charge": range(3, 10)}  # hittableFrameInd
CPU_CONTACT_FRAME = 6                                            # swingSoundFrame[0/1][1]
BAT_CONTACT_RANGE = ((-0.85, 0.15), (-0.35, 0.35))               # [trimmedBat] (near, far)
PERFECT_SPRITE = ((99.1, 100.9), (99.7, 100.3), (99.7, 100.3))   # ContactPerfectThresholds by type
FRAMES_TO_CHARGE = 12                                            # g_hitShorts.framesUntilChargeIsEnabled
# pitcher.c pitchingWindUpFunction, lbl_3_data_5F3C: A held this many frames from the press makes a
# charge pitch; letting go with fewer than PERFECT_WINDOW frames of windup left makes it perfect.
CHARGE_HOLD_FRAMES = 16
PERFECT_WINDOW = 15
# batter.c ifBunt: B held this many frames shows the bunt (FRAME_COUNT_HOLD_FOR_BUNT)
BUNT_HOLD_FRAMES = 8

CONTACT_TYPE = {0: "RIGHT_SOUR", 1: "RIGHT_NICE", 2: "PERFECT", 3: "LEFT_NICE", 4: "LEFT_SOUR",
                255: "NONE"}
SWING_KIND = {0: "slap", 1: "charge", 2: "star", 3: "bunt"}
PITCH_KIND = {0: "curve", 1: "charge", 2: "change-up"}
# g_Pitcher.ChargePitchType: 0 none, 1 charging (over-charged if still 1 at the release), 2 slider,
# 3 perfect
CHARGE_KIND = {0: "none", 1: "over-charged", 2: "slider", 3: "perfect"}
# The game's guided practice sets what a hit does (g_Practice.practice_hit..., batter.c), whatever
# the contact was. Practice is a match loop of its own, so instead of its mode, a placed hit skips
# the two branches (practice mode? an instruction showing?) where each of these three is worked out
PRACTICE_HIT = msb.REL_BSS + 0x34EF4 + 0x180  # s16 power, launch angle, direction
_IF_NOT_PRACTICE = {0x80650464: 0x4082002C, 0x80650478: 0x41800018,  # calculateHorizontalPower
                    0x80650B5C: 0x4082002C, 0x80650B70: 0x41800018,  # calculateVerticalAngle
                    0x80650EF4: 0x4082002C, 0x80650F08: 0x41800018}  # calculateBallHorizontalAngleHit
_NOP = 0x60000000

# The pitches pitch() throws, by the game's pitch type and charge type
PITCH_KINDS = ("curve", "change-up", "slider", "perfect", "over-charged", "star", "charged star")
BUNT_STATUS = {0: "NONE", 1: "STARTING", 2: "SHOWING", 3: "STRIKE", 4: "LATE", 5: "RETREATING",
               6: "6", 7: "PULLED_BACK"}
# mssbTypes.h CAPTAIN_STAR_TYPE: the captain whose star pitch or swing it is
STAR_TYPE = {0: "none", 1: "Mario", 2: "Luigi", 3: "Wario", 4: "Waluigi", 5: "DK", 6: "Diddy",
             7: "Bowser", 8: "Bowser Jr", 9: "Yoshi", 10: "Birdo", 11: "Peach", 12: "Daisy"}
TEAM_STARS = msb.G_GAMELOGIC + 0x14A   # g_GameLogic.TeamStars[2], by team

# Frames from a press reaching the pad to the swing starting; measured (see README).
PRESS_LATENCY = 1


def _f(b: bytes, o: int, n: int = 1):
    v = struct.unpack_from(f">{n}f", b, o)
    return list(v) if n > 1 else v[0]


def _h(b: bytes, o: int) -> int:
    return struct.unpack_from(">h", b, o)[0]


@dataclass
class Pitch:
    pitcher_char: int
    kind: str
    """The stat tracker's pitch type: curve, charge or change-up."""
    charge_kind: int
    """The stat tracker's charge pitch type: 2 slider, 3 perfect."""
    speed: int
    """g_Pitcher.pitchSpeed, the speed the pitch was thrown at."""
    in_air: bool
    hang_frames: int
    """g_Ball.pitchHangtimeCounter: frames since the release."""
    frames_to_batter: int
    """framesUntilBallReachesBatterZ: the game's own count of frames until the ball crosses the
    batter's z. Swinging now puts contact on swing frame frames_to_batter + 1."""
    frames_to_plate: int
    ball: list
    release: list
    predicted_x: float
    """g_Batter.predictedPitchXWhenBallReachesBatter: the straight-line guess of the ball's x at
    the batter, from the release and the ball now."""
    windup_left: int = 0
    """windupCountdownUntilBallReleased: frames of windup until the release."""
    charge_state: str = "none"
    """g_Pitcher.ChargePitchType as the windup sets it (CHARGE_KIND)."""
    star: bool = False
    """starPitchInd: a star pitch is being thrown."""
    star_type: str = "none"
    """starPitchType: whose captain star pitch, or none (a regular star pitch is none too)."""
    frames_until_unhittable: int = 0
    """framesUntilUnhittable: frames until the ball passes the front of the plate."""
    over_charged: bool = False
    """overChargeInd: A was still held at the release."""


def read_pitch(pen: Bullpen) -> Pitch:
    p = pen.read_bytes(G_PITCHER, 0x178)
    return Pitch(
        pitcher_char=_h(p, 0x11A), kind=PITCH_KIND.get(pen.read(PITCH_TYPE), "?"),
        charge_kind=pen.read(CHARGE_PITCH_TYPE), speed=p[0x14A], in_air=bool(p[0x152]),
        hang_frames=pen.read(G_BALL + 0x1B68, type="s16"),
        frames_to_batter=_h(p, 0x132), frames_to_plate=_h(p, 0x134),
        ball=_f(p, 0x0, 3), release=_f(p, 0x94, 3),
        predicted_x=pen.read(G_BATTER + 0x48, type="f32"),
        windup_left=_h(p, 0x126), charge_state=CHARGE_KIND.get(p[0x15F], str(p[0x15F])),
        star=bool(p[0x164]), star_type=STAR_TYPE.get(p[0x165], str(p[0x165])),
        frames_until_unhittable=p[0x155], over_charged=bool(p[0x163]),
    )


@dataclass
class Batter:
    char: int
    right_handed: bool
    ai: bool
    box: list
    """boxPosition: where the batter stands in the box (x moves with the stick or D-pad)."""
    bat: list
    contact_size: list
    """contactSize_capped: [slap, charge]."""
    power: list
    """hitPower_capped: [slap, charge]."""
    trimmed_bat: bool
    swinging: bool
    swing_kind: str
    swing_frame: int
    """framesSinceStartOfSwing: 0 before the swing."""
    swing_frame_at_contact: int
    """Stored_Frame_SwingContact_SinceMiss: the swing frame contact was made on (or the last
    frame of a miss)."""
    charge: float
    charging: int
    contact: bool
    contact_type: str
    contact_absolute: float
    """contactQualityAbsolute: 0-200, 100 dead centre."""
    contact_quality: float
    nice_thresholds: list
    """rightNiceThreshold, set at contact: the contact_absolute boundaries between sour, nice,
    perfect, nice and sour for this batter's contact size."""
    contact_pos: list
    direction: int
    """inputDirection at contact: 0 none, else toward or away (STICK_SIDEWAYS_INPUT)."""
    hittable_now: int
    """isBallInHittableZone: 1 if a swing started now could make contact."""
    bunting: bool = False
    """isBunting: B is held for a bunt."""
    bunt_status: str = "NONE"
    star_swing: bool = False
    """isStarSwing: the swing started with R held, star skills on."""
    stars_spent: bool = False
    """starSwing_starsHaveBeenSpent: the star swing took the team's stars."""


def read_batter(pen: Bullpen) -> Batter:
    b = pen.read_bytes(G_BATTER, 0xB0)
    return Batter(
        char=_h(b, 0x62), right_handed=b[0x7B] == 0, ai=bool(b[0x78]), box=_f(b, 0x4C, 3),
        bat=_f(b, 0x08, 3), contact_size=[b[0x82], b[0x83]], power=[b[0x80], b[0x81]],
        trimmed_bat=bool(b[0x8A]), swinging=bool(b[0x8D]),
        swing_kind=SWING_KIND.get(b[0x8B], str(b[0x8B])), swing_frame=_h(b, 0x66),
        swing_frame_at_contact=b[0x9B], charge=_f(b, 0x58), charging=b[0x9D],
        contact=bool(b[0x91]), contact_type=CONTACT_TYPE.get(b[0x92], str(b[0x92])),
        contact_absolute=_f(b, 0x40), contact_quality=_f(b, 0x44),
        nice_thresholds=_f(b, 0x30, 4), contact_pos=_f(b, 0x24, 3), direction=b[0xA9],
        hittable_now=b[0xAD], bunting=bool(b[0x8E]),
        bunt_status=BUNT_STATUS.get(b[0x8F], str(b[0x8F])), star_swing=bool(b[0xA1]),
        stars_spent=bool(b[0xA4]),
    )


@dataclass
class Swing:
    """What came of a swing() call."""
    asked_frame: int
    kind: str
    direction: str
    star: bool
    """The game made it a star swing (isStarSwing)."""
    pressed_at: int
    """The pitch's hang frame the press went in on."""
    contact: bool
    contact_frame: int | None
    """The swing frame contact was made on, as the game recorded it."""
    contact_type: str | None
    contact_absolute: float | None
    contact_quality: float | None
    box_x: float
    """boxPosition.x when the swing started, in the batter's own frame."""
    aimed_box_x: float | None
    """Where aim wanted the batter to stand; differs from box_x by more than half a step when the
    spot is past the batter's reach (HorizontalRangeNear/Far), which clamps the box."""
    ball_x: float | None
    """hitContactPos.x: where the bat met the ball along x (mirrored for a left-handed batter)."""
    horizontal_angle: int | None
    vertical_angle: int | None
    horizontal_power: int | None
    pitch: Pitch
    batter: Batter

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Throw:
    """What pitch() threw, as the game recorded it once the ball left the hand."""
    asked: str
    kind: str
    """The stat tracker's pitch type: curve, charge or change-up."""
    charge: str
    """CHARGE_KIND: none, slider, perfect or over-charged."""
    star: bool
    star_type: str
    """Whose captain star pitch, or none."""
    over_charged: bool
    """A was held through the release."""
    curve: str | None
    stars_before: int
    stars_after: int
    """The pitching team's stars before the pitch and at the release."""
    pitch: Pitch

    def to_dict(self) -> dict:
        return asdict(self)


def pitch(pen: Bullpen, port: int, kind: str = "curve", *, curve: str | None = None,
          tries: int = 20, on_windup: Callable[[], None] | None = None) -> Throw:
    """A human pitcher's pitch, from controller `port` (the fielding team's), as pitcher.c reads it:

    - curve: press A.
    - change-up: press A with the D-pad held down.
    - slider: hold A from the press for 16 frames or more and let go early in the windup.
    - perfect: hold A and let go in the windup's last 15 frames.
    - over-charged: hold A through the release. The game throws it as a slider at a random
      charge (overChargeInd); Throw.over_charged says so.
    - star: press A with R held. Needs star skills on, stars (5 for a captain's own star pitch,
      2 for another character's captain star pitch, 1 for a regular one) and pitcher stamina.
    - charged star: a star pitch with A held through the release.

    curve: "left" or "right" holds the D-pad that way from the release until the ball reaches the
    plate, which bends a curve ball.

    on_windup: called once, on the frame the windup starts, for the other controller to act
    before the release: a charge swing holds A from here (play_step's at_bat does).

    Call it from PRE_PITCH. Returns once the ball is released, so the batter can still swing.
    Raises if the pitch never goes or the game threw a different pitch than asked."""
    if kind not in PITCH_KINDS:
        raise BullpenError(f"kind must be one of {', '.join(PITCH_KINDS)}, not {kind}")
    if curve not in (None, "left", "right"):
        raise BullpenError(f"curve must be left or right, not {curve}")
    if pen.read(A.PitcherAIInd_Current) != 0:
        raise BullpenError("the CPU pitches this pitch, so no controller can throw it")
    team = pen.read(A.FieldingTeam, 4)
    stars_before = pen.read(TEAM_STARS + team)
    star = kind in ("star", "charged star")
    buttons = ["A"] + (["R"] if star else []) + (["DOWN"] if kind == "change-up" else [])
    hold = kind in ("slider", "perfect", "over-charged", "charged star")
    # A press during the new batter's walk-up is ignored, so press until the windup starts
    for _ in range(tries):
        if hold:
            pen.pad(port, buttons=buttons)
        else:
            pen.press(port, buttons, frames=3)
        if pen.run(until=[cond(A.PitcherActionState, msb.WINDUP)], frames=30).get("matched"):
            break
        pen.pad_clear(port)
        pen.run(frames=2)
    else:
        raise BullpenError(f"no pitch from controller {port}: is that the fielding team's?")
    if on_windup is not None:
        on_windup()

    if kind in ("over-charged", "charged star"):
        pass  # A stays held until the release below
    elif hold:
        # The first 16 frames decide a charge (ChargePitchType 1 once A has been held through
        # them); then letting go picks slider or perfect by the windup left.
        for _ in range(600):
            p = read_pitch(pen)
            if pen.read(A.PitcherActionState) != msb.WINDUP:
                pen.pad_clear(port)
                raise BullpenError(f"the windup ended before A was let go ({p.charge_state})")
            if p.charge_state == "over-charged" and pen.read(G_PITCHER + 0x160) == 0:
                if kind == "slider":
                    if p.windup_left <= PERFECT_WINDOW + 1:
                        pen.pad_clear(port)
                        raise BullpenError(f"the windup is too short for a slider: {p.windup_left} "
                                           f"frames left once the charge started")
                    pen.pad_clear(port)
                    break
                # Let go a few frames inside the perfect window, clear of the release
                if 3 <= p.windup_left <= PERFECT_WINDOW - 4:
                    pen.pad_clear(port)
                    break
            pen.run(frames=1)
    r = pen.run(until=[cond(A.PitcherActionState, msb.IN_AIR)], frames=600)
    pen.pad_clear(port)
    if not r.get("matched"):
        raise BullpenError("the pitch was never released")
    p = read_pitch(pen)
    if curve:
        frames = max(1, p.frames_to_plate)
        pen.pad_script(port, [{"frames": frames, "buttons": [curve.upper()]}, {"frames": 1}])
    throw = Throw(asked=kind, kind=p.kind, charge=CHARGE_KIND.get(p.charge_kind, str(p.charge_kind))
                  if p.kind == "charge" else "none", star=p.star, star_type=p.star_type,
                  over_charged=p.over_charged, curve=curve, stars_before=stars_before,
                  stars_after=pen.read(TEAM_STARS + team), pitch=p)
    want = {"curve": ("curve", "none", False), "change-up": ("change-up", "none", False),
            "slider": ("charge", "slider", False), "perfect": ("charge", "perfect", False),
            "over-charged": ("charge", "slider", False)}
    if star:
        if not p.star:
            raise BullpenError(f"no star pitch: the team had {stars_before} stars; check star "
                               "skills, the pitcher's stamina and the star cost")
    elif (throw.kind, throw.charge, throw.star) != want[kind] or (
            throw.over_charged != (kind == "over-charged")):
        raise BullpenError(f"asked for a {kind}, but the game threw {throw.kind}/{throw.charge}"
                           f"{' (star)' if throw.star else ''}")
    return throw


def aim_offset(char_id: int, contact_absolute: float) -> float:
    """How far from the batter's spot (ball x minus box x, the batter's way round) the ball must
    cross for this contactQualityAbsolute: 100 dead centre, scaled by the batter's reach toward
    the plate (HorizontalRangeNear) below 100 and away from it (HorizontalRangeFar) above."""
    a = Character(char_id).attributes
    if contact_absolute >= 100:
        return (contact_absolute - 100) / 100 * a.horizontal_range_far
    return (100 - contact_absolute) / 100 * a.horizontal_range_near


def box_spot(b: Batter, pitch: Pitch, aim: float) -> float:
    """Where to stand (boxPosition.x) for this contactQualityAbsolute on this pitch. The box is in the batter's
    own frame (mirrored for a left-handed batter), as is hitContactPos.x; calculateContactAndHitType flips a
    left-hander's offset once more."""
    sign = 1 if b.right_handed else -1
    return sign * pitch.predicted_x - sign * aim_offset(b.char, aim)


def box_step(b: Batter, pitch: Pitch, aim: float) -> list[str]:
    """The D-pad press that walks the batter toward box_spot; none once there."""
    return step_toward(b, box_spot(b, pitch, aim))


def step_toward(b: Batter, want: float) -> list[str]:
    """The D-pad press that walks the batter toward this boxPosition.x; none once there."""
    half_step = Character(b.char).attributes.box_move_speed / 2
    if want > b.box[0] + half_step:
        return ["RIGHT"] if b.right_handed else ["LEFT"]
    if want < b.box[0] - half_step:
        return ["LEFT"] if b.right_handed else ["RIGHT"]
    return []


def frame_if_now(pitch: Pitch, input_delay: int = 0) -> int:
    """The swing frame contact would come on, for a swing pressed now."""
    return pitch.frames_to_batter + 1 - (PRESS_LATENCY + input_delay)


@contextmanager
def _practice_hit(pen: Bullpen, hit: tuple[int, int, int]):
    direction, launch, power = hit
    for addr, instruction in _IF_NOT_PRACTICE.items():
        if pen.read(addr, 4) != instruction:
            raise BullpenError(f"the game's hit code isn't where it should be ({addr:#x})")
    for i, value in enumerate((power, launch, direction)):
        pen.write(PRACTICE_HIT + 2 * i, value & 0xFFFF, 2)
    for addr in _IF_NOT_PRACTICE:
        pen.write_code(addr, _NOP)
    try:
        yield
    finally:
        for addr, instruction in _IF_NOT_PRACTICE.items():
            pen.write_code(addr, instruction)


def _hold(pen: Bullpen, port: int, buttons: list[str], stick=None) -> None:
    pen.pad(port, buttons=buttons, stick=stick)


def swing(pen: Bullpen, contact_frame: int = CPU_CONTACT_FRAME, *, kind: str = "slap",
          direction: str = "none", stick: str = "none", aim: float | None = None,
          box_x: float | None = None, middle: bool = False, port: int = 0, star: bool = False,
          hit: tuple[int, int, int] | None = None) -> Swing:
    """Swing so the bat meets the ball on swing frame `contact_frame`.

    Call it while the human bats, before the pitch is released (from PRE_PITCH, say). A slap can
    also be called after a human pitcher's pitch() returns at the release, and so can a charge
    whose A has been held since the windup (pitch(..., on_windup=...)).

    kind: "slap" (press A) or "charge" (hold A from the windup, let go to swing).
    direction: "none", "pull" or "push": the stick held through the swing, read at contact.
    stick: "none", "up" or "down", held with it and also read at contact: down lifts the ball, up
    keeps it on the ground.
    aim: a contactQualityAbsolute to stand for (100 is dead centre, a perfect); the batter walks
    the box with the D-pad from the release until the swing starts. None stands still.
    box_x: the boxPosition.x to walk to instead. aim follows the game's straight-line guess of where
    the ball crosses, so on a curving pitch it can end up 20 off; tas.scout() knows the real spot.
    middle: make the CPU throw its batting-practice pitch, straight down the middle.
    star: hold R as the swing starts, which makes it a star swing (batter.c) if star skills are on;
    the stars are spent at contact. Swing.star says whether the game made it one.
    hit: (direction, launch angle, power) to give the ball instead of what the contact would. The
    game does it itself, as in guided practice, on the contact frame alone: everything else about
    the pitch, the contact and the play is as usual. Angles are the game's, 0x1000 to a turn:
    direction 0x200 is the first base line, 0x400 centre field and 0x600 the third base line; a
    launch angle under 0 goes into the ground. Power runs from about 40 (a dribbler) to 250.

    Returns what happened, with the game's own record of the contact frame and contact quality.
    Raises if the frame can't make contact (slap 2-10, charge 3-9) or the pitch is already too
    close to reach it.
    """
    if kind not in HITTABLE_FRAMES:
        raise BullpenError(f"kind must be slap or charge, not {kind}")
    if contact_frame not in HITTABLE_FRAMES[kind]:
        r = HITTABLE_FRAMES[kind]
        raise BullpenError(f"a {kind} can only make contact on swing frames {r[0]}-{r[-1]}")
    if direction not in ("none", "pull", "push"):
        raise BullpenError(f"direction must be none, pull or push, not {direction}")
    if stick not in hits.STICKS:
        raise BullpenError(f"stick must be none, up or down, not {stick}")
    if middle:
        pen.write(A.AIPitchDownTheMiddle, 1)
    batter = read_batter(pen)
    pull = "LEFT" if batter.right_handed else "RIGHT"
    push = "RIGHT" if batter.right_handed else "LEFT"
    side = {"none": [], "pull": [pull], "push": [push]}[direction]
    side += [] if stick == "none" else [stick.upper()]

    if kind == "charge":
        if pen.read(A.PitcherActionState) == msb.IN_AIR:
            # Past the windup: only a charge already started there can still swing
            if not read_batter(pen).charging:
                raise BullpenError("a charge swing holds A from the windup, and the pitch is "
                                   "already released: start it with pitch(..., on_windup=...)")
        else:
            pen.run(until=[cond(A.PitcherActionState, msb.WINDUP)], frames=4000)
        _hold(pen, port, ["A"])
    r = pen.run(until=[cond(A.PitcherActionState, msb.IN_AIR)], frames=4000)
    if not r.get("matched"):
        raise BullpenError("the pitch was never released")

    pressed_at = None
    aimed = None
    for _ in range(200):
        pitch = read_pitch(pen)
        would_be = frame_if_now(pitch, pen.input_delay)
        if would_be < contact_frame:
            raise BullpenError(f"too late for swing frame {contact_frame}: the ball crosses in "
                               f"{pitch.frames_to_batter} frames")
        held = ["A"] if kind == "charge" else []
        if would_be == contact_frame:
            # The box still moves on the frame the swing starts, so the direction comes in on the
            # next one (swing frame 2 at the earliest is the first contact frame).
            pressed_at = pitch.hang_frames
            _hold(pen, port, (["A"] if kind == "slap" else []) + (["R"] if star else []))
            pen.run(frames=1)
            break
        if aim is not None or box_x is not None:
            b = read_batter(pen)
            aimed = box_x if box_x is not None else box_spot(b, pitch, aim)
            _hold(pen, port, held + step_toward(b, aimed))
        pen.run(frames=1)
    if pressed_at is None:
        raise BullpenError("the pitch never came in range")

    # Through the swing: keep the direction held until contact or the swing's hittable frames end
    star_swing = False
    if pen.input_delay:     # the press is still on its way
        _hold(pen, port, side)
        pen.run(frames=pen.input_delay)
    for _ in range(20):
        _hold(pen, port, side)
        b = read_batter(pen)
        star_swing = star_swing or b.star_swing
        if b.contact or b.swing_frame > 14 or not b.swinging:
            break
        if hit is not None and b.swing_frame == contact_frame - 1:
            with _practice_hit(pen, hit):
                pen.run(frames=1)
        else:
            pen.run(frames=1)
    pen.pad_clear(port)
    b = read_batter(pen)
    pitch = read_pitch(pen)
    hit = b.contact
    angles = pen.read_bytes(G_BALL + 0x1B9A, 6) if hit else None
    return Swing(
        asked_frame=contact_frame, kind=kind, direction=direction, star=star_swing,
        pressed_at=pressed_at,
        contact=hit, contact_frame=b.swing_frame_at_contact if hit else None,
        contact_type=b.contact_type if hit else None,
        contact_absolute=b.contact_absolute if hit else None,
        contact_quality=b.contact_quality if hit else None,
        box_x=b.box[0], aimed_box_x=aimed, ball_x=b.contact_pos[0] if hit else None,
        horizontal_angle=struct.unpack_from(">h", angles, 2)[0] if hit else None,
        vertical_angle=struct.unpack_from(">h", angles, 0)[0] if hit else None,
        horizontal_power=struct.unpack_from(">h", angles, 4)[0] if hit else None,
        pitch=pitch, batter=b,
    )


# ---- Knowing the hit before the swing ----

STADIUM = 0x800E8705                             # g_d_GameSettings.StadiumID
CAPTAIN_ROSTER_LOC = msb.G_GAMELOGIC + 0xF4      # s32[2], by team
CHARGE_DOWN_ENDS = 180                           # g_hitShorts.frameChargeDownEnds


def read_at_bat(pen: Bullpen, mods: frozenset[Mod] = frozenset()) -> HitInputs:
    """Who bats against which pitch, as pyrio.sim takes it, with a plain slap to fill the swing in
    (hits.inputs_for puts a real one in). Before the release the pitch is still unknown, and it
    reads as a curve. mods: the gecko mods the game runs that change hits (pyrio.sim.Mod)."""
    b = pen.read_bytes(G_BATTER, 0xB0)
    p = pen.read_bytes(G_PITCHER, 0x178)
    team = pen.read(A.BattingTeam, 4)
    batter, pitcher = Character(_h(b, 0x62)), Character(_h(p, 0x11A))
    kind = PitchType.CURVE
    charge = None
    if pen.read(A.PitcherActionState) == msb.IN_AIR:
        kind = (PitchType.CURVE, PitchType.CHARGE, PitchType.CHANGE_UP)[pen.read(PITCH_TYPE)]
        if kind is PitchType.CHARGE:
            charge = {1: ChargeType.CAPTAIN_STAR, 3: ChargeType.PERFECT}.get(
                pen.read(CHARGE_PITCH_TYPE), ChargeType.SLIDER)
    base = batter.attributes
    superstar = (b[0x80], b[0x81]) != (min(base.slap_hit_power, 100), min(base.charge_hit_power, 100))
    tired = p[0x14B] == 0 and pitcher.attributes.cursed_ball > 0
    boosted = pitcher.attributes.with_superstar()
    return HitInputs(
        batter=batter, pitcher=pitcher, pitch_type=kind, charge_type=charge,
        swing=SwingType.SLAP, batting_hand=Hand.RIGHT if b[0x7B] == 0 else Hand.LEFT,
        batter_x=0.0, ball_x=0.0, ball_z=_f(b, 0x54), chemistry_links_on_base=min(b[0xAA], 3),
        stars=min(pen.read(TEAM_STARS + team), 5),
        is_captain=pen.read(CAPTAIN_ROSTER_LOC + 4 * team, 4) == _h(b, 0x60),
        batter_is_superstar=superstar, is_easy_batting=bool(b[0x7A]),
        pitcher_is_superstar=(boosted.cursed_ball != pitcher.attributes.cursed_ball
                              and p[0x14B] == boosted.cursed_ball),
        is_star_pitch=bool(p[0x164]), pitcher_stamina=0 if tired else 10,
        stadium=Stadium(pen.read(STADIUM)), mods=mods)


@dataclass(frozen=True)
class Forecast:
    """A pitch's contact, before it happens."""
    at_bat: HitInputs
    """The batter, pitcher, pitch and where the ball crosses."""
    rng: Rng
    """The random state on the frame the ball crosses the batter: every swing at it gets this."""
    frames: int
    """Frames from the release to contact."""
    box_x: float
    """Where the batter stands (boxPosition.x), before any walking."""
    walk_frames: int
    """Frames there are to walk the box before the earliest swing starts."""
    kinds: tuple[str, ...]
    """The swings that can still be made."""
    charges: dict[int, tuple[float, float]]
    """The charge (up, down) a charge swing has by its contact frame."""

    def aims(self, step: int = 10) -> list[float]:
        """contactQualityAbsolute values the batter can reach in time, about `step` apart. He walks
        in whole steps, so these are what his actual spots give, and a perfect may not be one."""
        a = self.at_bat.batter.attributes
        sign = 1 if self.at_bat.batting_hand is Hand.RIGHT else -1
        spots = {min(max(self.box_x + k * a.box_move_speed, a.horizontal_range_near),
                     a.horizontal_range_far)
                 for k in range(-self.walk_frames, self.walk_frames + 1)}
        reached = [hits.aim_at(self.at_bat.batter, sign * (self.at_bat.ball_x - x)) for x in spots]
        reached = [aim for aim in reached if 0 <= aim <= 200]
        if not reached:
            return []
        near = {min(reached, key=lambda aim: abs(aim - want)) for want in range(0, 201, step)}
        return sorted(near)

    def swing_args(self, hit: Hit) -> dict:
        """swing()'s arguments for a hit from a scouted pitch, standing on the exact spot."""
        args = hit.choice.swing_args()
        args.pop("aim", None)
        sign = 1 if self.at_bat.batting_hand is Hand.RIGHT else -1
        spot = self.at_bat.ball_x - sign * hits.offset(self.at_bat.batter, hit.choice.aim)
        return {**args, "box_x": round(spot, 5)}

    def menu(self, goal: Goal = Goal(), **which) -> list[Hit]:
        """Every hit this pitch allows (hits.menu), farthest first."""
        which.setdefault("kinds", self.kinds)
        which.setdefault("aims", self.aims())
        return hits.menu(self.at_bat, self.rng, goal, charges=self.charges, **which)

    def to_dict(self) -> dict:
        return {"rng_at_contact": list(self.rng.values), "frames_to_contact": self.frames,
                "batter": self.at_bat.batter.label, "pitcher": self.at_bat.pitcher.label,
                "pitch": self.at_bat.pitch_type.name, "ball_x": round(self.at_bat.ball_x, 4),
                "aims": [round(a, 1) for a in self.aims()], "swings": list(self.kinds)}


def charges_by_frame(frames: int, full: int, down_begins: int) -> dict[int, tuple[float, float]]:
    """The charge (up, down) for each contact frame, if the ball crosses `frames` frames after the
    charge began (batterSetChargeDown). A swing that meets it on frame 3 starts 3 frames before."""
    out = {}
    for contact_frame in HITTABLE_FRAMES["charge"]:
        held = max(0, frames - contact_frame)
        down = 0.0
        if held >= full:
            over = held - down_begins
            down = 1.0 if over <= 0 else max(0.0, 1.0 - over / (CHARGE_DOWN_ENDS - down_begins))
        out[contact_frame] = min(1.0, held / full), down
    return out


def forecast(pen: Bullpen, mods: frozenset[Mod] = frozenset()) -> Forecast:
    """The contact of the pitch in flight, without playing it. The random numbers are exact, unless
    a captain star pitch or the CPU batter still draws. Where the ball crosses is the game's own
    straight-line guess, which a curve still bends; swing() keeps correcting for that.
    tas.scout() gives the same before the pitch is thrown."""
    p = read_pitch(pen)
    if pen.read(A.PitcherActionState) != msb.IN_AIR or p.frames_to_batter <= 0:
        raise BullpenError("forecast needs a pitch in flight that hasn't reached the batter")
    b = read_batter(pen)
    sign = 1 if b.right_handed else -1
    at_bat = replace(read_at_bat(pen, mods), ball_x=sign * p.predicted_x)
    kinds: tuple[str, ...] = ("slap",)
    charges: dict[int, tuple[float, float]] = {}
    if b.charging:
        raw = pen.read_bytes(G_BATTER + 0x70, 6)
        charges = charges_by_frame(_h(raw, 4) + p.frames_to_batter + 2, _h(raw, 0), _h(raw, 2))
        kinds = ("charge",)
    return Forecast(at_bat=at_bat, rng=read_rng(pen).step(p.frames_to_batter),
                    frames=p.hang_frames + p.frames_to_batter, box_x=b.box[0],
                    walk_frames=max(0, p.frames_to_batter - 11), kinds=kinds,
                    charges=charges)


def pick(found: list[Hit], goal: Goal) -> Hit:
    """The hit to go for. Where on the bat the ball is met can be a little off what was asked, so
    take the swing whose neighbours on the bat meet the goal too, then the farthest hit."""
    spots: dict[tuple, set[float]] = {}
    swing_of = lambda c: (c.kind, c.contact_frame, c.direction, c.stick)  # noqa: E731
    for h in found:
        spots.setdefault(swing_of(h.choice), set()).add(h.choice.aim)

    def score(h: Hit):
        near = sum(1 for a in spots[swing_of(h.choice)] if 0 < abs(a - h.choice.aim) <= 20)
        return near, h.result.distance
    return max(found, key=score)


def swing_for(pen: Bullpen, goal: Goal | dict, *, port: int = 0, kinds: tuple[str, ...] | None = None,
              mods: frozenset[Mod] = frozenset()) -> tuple[Swing, Hit]:
    """Wait for the release, work out every hit the pitch allows, and swing for one that meets the
    goal. Returns the swing as the game recorded it, and the hit predicted before it.

    Call it like swing(). To allow a charge swing, A has to be held from the windup already.
    kinds: ("star",) for a star swing. Raises if this pitch has no such hit; tas.find_hit() looks for
    a pitch that does."""
    goal = Goal.parse(goal) if isinstance(goal, dict) else goal
    r = pen.run(until=[cond(A.PitcherActionState, msb.IN_AIR)], frames=4000)
    if not r.get("matched"):
        raise BullpenError("the pitch was never released")
    coming = forecast(pen, mods)
    found = coming.menu(goal, **({"kinds": kinds} if kinds else {}))
    if not found:
        raise BullpenError(f"no swing at this pitch gives that hit (RNG {coming.rng.values})")
    hit = pick(found, goal)
    if hit.choice.kind == "bunt":
        raise BullpenError("swing_for can't bunt: use bunt()")
    return swing(pen, port=port, **hit.choice.swing_args()), hit


@dataclass
class Bunt:
    """What came of a bunt() call."""
    pulled_back: bool
    """The bat was pulled back before the ball arrived (bunt status 7): the pitch counts as taken,
    so a pitch in the zone is still a strike."""
    contact: bool
    contact_type: str | None
    contact_absolute: float | None
    bunt_status: str
    """The last bunt status seen: SHOWING, STRIKE (contact or a miss), LATE, PULLED_BACK, ..."""
    missed: bool
    """missedBuntStatus: the ball got past the bat."""
    horizontal_angle: int | None
    vertical_angle: int | None
    batter: Batter

    def to_dict(self) -> dict:
        return asdict(self)


def bunt(pen: Bullpen, *, port: int = 0, aim: float | None = None, middle: bool = False,
         pull_back: bool = False) -> Bunt:
    """Bunt: hold B from the windup, so the bat is shown before the pitch arrives (batter.c ifBunt:
    8 frames of B shows it), and keep it out until the ball meets the bat or goes by.

    aim: a contactQualityAbsolute to stand for, as in swing(); the batter walks the box during the
    pitch. pull_back: let go of B while the ball is still more than 15 frames from the plate, which
    pulls the bat back (the move a CPU batter makes when it fakes a bunt); the pitch is then judged
    as a take.

    Call it with the human batting, from PRE_PITCH or after a human pitcher's pitch() has thrown
    (the release leaves time to show the bunt). On contact the ball is live."""
    if middle:
        pen.write(A.AIPitchDownTheMiddle, 1)
    if pen.read(A.PitcherActionState) not in (msb.WINDUP, msb.IN_AIR):
        r = pen.run(until=[cond(A.PitcherActionState, msb.WINDUP)], frames=4000)
        if not r.get("matched"):
            raise BullpenError("the pitcher never started the windup")
    _hold(pen, port, ["B"])
    status_seen = "NONE"
    released = False
    for _ in range(400):
        b = read_batter(pen)
        status_seen = b.bunt_status if b.bunt_status != "NONE" else status_seen
        state = pen.read(A.PitcherActionState)
        if b.contact or b.bunt_status in ("STRIKE", "PULLED_BACK", "LATE") or state in (4, 5, 6):
            break
        step: list[str] = []
        if state == msb.IN_AIR:
            p = read_pitch(pen)
            if pull_back and not released and b.bunt_status == "SHOWING" and p.frames_until_unhittable > 18:
                released = True
            if aim is not None and not released:
                step = box_step(b, p, aim)
        _hold(pen, port, ([] if released else ["B"]) + step)
        pen.run(frames=1)
    else:
        pen.pad_clear(port)
        raise BullpenError("the bunt never resolved")
    if pull_back:
        # Watch the pull-back through: status 7, then back to none
        for _ in range(60):
            b = read_batter(pen)
            if b.bunt_status == "PULLED_BACK":
                status_seen = "PULLED_BACK"
                break
            if b.bunt_status in ("STRIKE", "LATE") or b.contact:
                break
            pen.run(frames=1)
    pen.pad_clear(port)
    b = read_batter(pen)
    hit = b.contact
    angles = pen.read_bytes(G_BALL + 0x1B9A, 6) if hit else None
    return Bunt(
        pulled_back=status_seen == "PULLED_BACK", contact=hit,
        contact_type=b.contact_type if hit else None,
        contact_absolute=b.contact_absolute if hit else None,
        bunt_status=b.bunt_status if b.bunt_status != "NONE" else status_seen,
        missed=bool(pen.read(G_BATTER + 0x90)) if not hit else False,
        horizontal_angle=struct.unpack_from(">h", angles, 2)[0] if hit else None,
        vertical_angle=struct.unpack_from(">h", angles, 0)[0] if hit else None,
        batter=b,
    )
