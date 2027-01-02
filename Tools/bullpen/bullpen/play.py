"""Plays scripted at-bats as the human batting team, and searches for inputs that produce a play.

A plan is a list of steps, one per pitch, for the batter on controller 1 (port 0):
  {"do": "take"}                          let the pitch go by
  {"do": "swing", "delay": 23}            swing (A) 23 frames after the pitch leaves the hand
  {"do": "swing", "delay": 23, "stick": [128, 255], "button": "A"}
  {"do": "swing", "delay": 40, "steal": true}   send every runner on the windup, then swing
  {"do": "steal"}                         send every runner on the windup, don't swing
  {"do": "steal", "when": "pre"}          ... as soon as the pitcher is set ("pre"), on the windup,
  {"do": "steal", "when": "release", "delay": 10}   or `delay` frames after the release
  {"do": "pickoff"}                       the CPU pitcher throws over while the runners break
  {"do": "pickoff", "lead": false}        ... with the runners staying on base
  {"do": "bunt"}                          show a bunt from the windup and keep it out (batting.bunt)
  {"do": "bunt", "pull_back": true}       ... and pull it back before the ball arrives
  {"do": "hit", "goal": {"outcome": "home_run"}}    work out from the pitch's random numbers which
                                          swing gives that hit (a hits.Goal), and make it
  {"do": "hit", "swing": {"contact_frame": 6, "direction": "pull", "stick": "down", "aim": 100}}
                                          batting.swing's own arguments
A swing step with "star": true holds R as it swings, for a star swing.
Any step can add "middle": true, so the CPU pitcher throws straight down the middle (the game's
batting-practice pitch: no curve, no charge, no pickoff), which makes swing timing repeatable,
and "pause": true, to open and close the pause menu before the pitch ("pause_frames" long), and
"swap": "UP", for a human fielding team's pitcher to trade places there with the fielder in that direction.

When the human's team is in the field the step pitches instead: A on controller 1, aimed with
"pitch_stick" if given, or "pitch": one of batting.PITCH_KINDS ("curve", "change-up", "slider",
"perfect", "over-charged", "star", "charged star") for that pitch (batting.pitch), with "curve":
"left" or "right" to bend it, "mound": -20 to walk 20 frames to the pitcher's D-pad left first (20
for right), and "wait": 30 to hold the ball that many frames. A CPU batter's choices are drawn at
set moments of the pitch, so each wait gives it other ones (tas.py searches them). "field":
{"throw_to": "FIRST"} fields the ball with a GoodFielder.

Because the emulator is deterministic (single core, fixed clock), the same HUD and plan replay the
same game. find_step() tries candidates for one pitch, each from a snapshot of the same moment.
"""

from __future__ import annotations

import time
from contextlib import nullcontext
from pathlib import Path
from typing import Callable

from . import batting, msb, statfile
from .client import Bullpen, BullpenError
from .msb import A, cond

# Watched during each pitch, so an outcome can be judged after the play is over
_WATCH = [
    {"addr": A.ContactResult, "size": 1},
    {"addr": A.FinalResult, "size": 1},
    {"addr": A.Outs, "size": 1},
    {"addr": A.NumOutsDuringPlay, "size": 1},
    {"addr": A.AwayScore, "size": 2},
    {"addr": A.HomeScore, "size": 2},
    {"addr": A.EndOfGameFlag, "size": 1},
    {"addr": A.GameControlStateCurr, "size": 1},
    {"addr": A.LiveBallReason, "size": 1},
] + [{"addr": A.RunnerOutType + msb.RUNNER_SIZE * b, "size": 1} for b in range(4)] + [
    {"addr": A.RunnerCurrentBase + msb.RUNNER_SIZE * b, "size": 1} for b in range(4)] + [
    {"addr": A.RunnerStealing + msb.RUNNER_SIZE * b, "size": 1} for b in range(1, 4)]


def _addr_name(addr: str) -> str:
    a = int(addr, 16)
    for name, value in vars(A).items():
        if not name.startswith("_") and value == a:
            return name
    for b in range(4):
        if a == A.RunnerOutType + msb.RUNNER_SIZE * b:
            return f"Runner{b}OutType"
        if a == A.RunnerStealing + msb.RUNNER_SIZE * b:
            return f"Runner{b}Stealing"
        if a == A.RunnerCurrentBase + msb.RUNNER_SIZE * b:
            return f"Runner{b}CurrentBase"
    return addr


def game_over(pen: Bullpen) -> bool:
    state = pen.read(A.GameControlStateCurr)
    return state in (msb.END_OF_GAME, msb.MVP) or (pen.read(A.EndOfGameFlag) == 1 and state == msb.TRANSITION)


def left_game(pen: Bullpen) -> bool:
    """The match isn't loaded: it was quit, or the console was reset."""
    return pen.read(A.LoadedRel, 2) != 5


def _leave(pen: Bullpen, step: dict) -> dict:
    """The steps that aren't a pitch: quitting, resetting the console, and what the menus start."""
    from . import menus
    do = step["do"]
    if do == "quit":
        files = menus.quit_to_main_menu(pen, int(step.get("port", 0)))
        return {"do": do, "files": [p.name for p in files]}
    if do == "reset":
        when = step.get("when", "ready")
        if when in ("pitch", "play", "replay"):
            msb.wait_for_pitch_ready(pen)
            bat = pen.read(A.BattingTeam, 4)
            batting.pitch(pen, 1 - bat, "change-up")
            if when != "pitch":
                batting.swing(pen, port=bat, aim=100, hit=[0x400, 200, 150] if when == "play" else [0x400, 330, 250])
                if not pen.run(until=[cond(A.GameControlStateCurr, msb.LIVE_BALL)], frames=300).get("matched"):
                    raise BullpenError("the ball was never in play")
                pen.run(frames=20)
            if when == "replay":
                pen.pad_clear()
                if not pen.run(until=[cond(REPLAY, 0, "!=")], frames=2400).get("matched"):
                    raise BullpenError("the home run had no replay to reset in; are replays off?")
                pen.run(frames=30)
        elif when == "now":     # right after the last play, before the next at bat is up
            pass
        elif when == "ready":
            msb.wait_for_pitch_ready(pen)
        else:
            raise BullpenError(f"unknown time for a reset: {when}")
        # The game only listens to the button once its title screens have run (enableReset,
        # boot_scenes.c), and Rio boots past those
        pen.write(RESET_ENABLED, 1, size=4)
        pen.write(RESET_READY, 1)
        pen.reset()
        if not pen.run(until=[cond(A.LoadedRel, 5, "!=", size=2)], frames=600).get("matched"):
            raise BullpenError("the reset didn't end the game")
        pen.run(frames=60)
        return {"do": do, "when": when}
    if do == "stop":
        return {"do": do}
    if do == "desync":
        # A star more on the guest's side alone: in the checksum the two clients compare, and nothing
        # a plain play depends on, so the games still take the same frames
        stars = batting.TEAM_STARS + pen.read(A.BattingTeam, 4)
        pen.guest.write(stars, pen.read(stars) + 1)
        pen.run(frames=int(step.get("frames", 480)))   # the clients compare sums five seconds old
        return {"do": do}
    if do == "menu_game":
        menus.wait_for_main_menu(pen)
        menus.start_exhibition(pen, players=int(step.get("players", 1)))
        msb.wait_for_game_start(pen)
        return {"do": do}
    if do == "mode":
        menus.wait_for_main_menu(pen)
        menus.enter_mode(pen, step["mode"])
        for _ in range(int(step.get("presses", 60))):
            pen.press(0, ["A"], frames=3)
            pen.run(frames=20)
        return {"do": do, "mode": step["mode"]}
    raise BullpenError(f"unknown step {step}")


# Steps that aren't a pitch:
#   {"do": "quit", "port": 0}        that controller's player pauses and returns to the main menu
#   {"do": "reset", "when": "ready"} the console's reset button: before a pitch ("ready"), with the
#                                    pitch in the air ("pitch"), with the ball in play ("play"), or
#                                    during a home run's replay ("replay"), or straight after the
#                                    last play ("now")
#   {"do": "stop"}                   last: close the emulator with the game unfinished (crash.* files)
#   {"do": "desync"}                 in a netplay game: make the two sides differ, and wait for the
#                                    client to notice
#   {"do": "menu_game"}              start a fresh exhibition game from the main menu, against the CPU
#                                    or with "players": 2
#   {"do": "mode", "mode": "practice"}   last: play some of a mode that isn't recorded
NOT_PITCHES = ("quit", "reset", "stop", "desync", "menu_game", "mode")
REPLAY = 0x8088A81A             # g_Stats.replayInd
RESET_ENABLED, RESET_READY = 0x803CBBAC, 0x80366178    # resetEnabled; lbl_80366158[0x20], main.c


def ends_early(plan: list[dict]) -> bool:
    """The plan leaves no game to finish."""
    return bool(plan) and plan[-1].get("do") in ("stop", "mode")


def _open_pause(pen: Bullpen, port: int) -> None:
    for _ in range(10):
        pen.press(port, ["START"], frames=3)
        if pen.run(until=[cond(A.IsPaused, 0, "!=")], frames=30).get("matched"):
            return
    raise BullpenError("START didn't pause the game")


PAUSE = msb.REL_BSS + 0x34C90   # pauseControl (pause_menu.h)
PAUSE_SCREEN, PAUSE_STATE, PAUSE_CURSOR, PAUSE_POSITIONS = PAUSE + 0x1D1, PAUSE + 0x1D2, PAUSE + 0x1DA, PAUSE + 0x242


def swap_pitcher(pen: Bullpen, toward: str) -> None:
    """The fielding team pauses, and its pitcher trades places with the fielder toward UP, LEFT or
    RIGHT of them on the pause menu's fielding screen."""
    port = 1 - pen.read(A.BattingTeam, 4)

    def positions() -> list[int]:
        return [pen.read(PAUSE_POSITIONS + 2 * i, type="s16") for i in range(9)]

    def on(screen: int, state: int, what: str) -> None:
        if not pen.run(until=[cond(PAUSE_SCREEN, screen), cond(PAUSE_STATE, state)], mode="all",
                       frames=300).get("matched"):
            raise BullpenError(f"the pause menu didn't get to {what}")
        pen.run(frames=20)

    _open_pause(pen, port)
    on(2, 2, "its first screen")
    before = positions()
    for button in ("DOWN", "A"):    # from Resume to the fielders
        pen.press(port, [button], frames=3)
        pen.run(frames=20)
    on(4, 4, "the fielders")
    # The buttons the game presses itself when it changes a tired pitcher (positionSwapScreenInputs)
    for button in ("DOWN", "DOWN", "DOWN", "A", toward, "A", "B", "B"):
        pen.press(port, [button], frames=3)
        pen.run(frames=40)
    on(2, 2, "its first screen again")
    if positions() == before:
        raise BullpenError(f"nobody traded places with the pitcher going {toward}")
    for button in ("B", "A"):       # B goes to Resume
        pen.press(port, [button], frames=3)
        pen.run(frames=20)
    if not pen.run(until=[cond(A.IsPaused, 0)], frames=900).get("matched"):
        raise BullpenError("the game didn't go on after the swap")
    msb.wait_for_pitch_ready(pen)


def pause(pen: Bullpen, port: int = 0, frames: int = 60) -> None:
    """Open the pause menu before the pitch, stay in it, and close it (START both times)."""
    _open_pause(pen, port)
    pen.run(frames=frames)
    for _ in range(10):
        pen.press(port, ["START"], frames=3)
        if pen.run(until=[cond(A.IsPaused, 0)], frames=60).get("matched"):
            return
    raise BullpenError("START didn't unpause the game")


PITCHER_X = msb.G_PITCHER + 0x8C


def throw(pen: Bullpen, step: dict, port: int = 0) -> batting.Throw:
    """A human pitcher's pitch as a step gives it: walk the mound, wait, throw. Returns at the
    release."""
    if step.get("mound"):
        # He can't move during a new batter's walk-up, so count from the first frame he does
        x = pen.read(PITCHER_X, type="f32")
        pen.pad(port, buttons=["LEFT" if step["mound"] < 0 else "RIGHT"])
        for _ in range(400):
            pen.run(frames=1)
            if pen.read(PITCHER_X, type="f32") != x:
                break
        else:
            pen.pad_clear(port)
            raise BullpenError("the pitcher didn't move: he is at that end of the mound already")
        if abs(int(step["mound"])) > 1:
            pen.run(frames=abs(int(step["mound"])) - 1)
        pen.pad_clear(port)
    if step.get("wait"):
        pen.run(frames=int(step["wait"]))
    return batting.pitch(pen, port, step.get("pitch") or "curve", curve=step.get("curve"))


def play_step(pen: Bullpen, step: dict, port: int = 0) -> dict:
    """Play one pitch and return what happened: the state before and after, and a trace."""
    ready = msb.wait_for_pitch_ready(pen)
    if not ready["matched"]:
        raise BullpenError("the pitcher never got ready for the next pitch")
    before = msb.read_state(pen)
    do = step.get("do", "take")
    trace: list = []
    fielded: dict = {}
    if step.get("pause"):
        pause(pen, port, frames=int(step.get("pause_frames", 60)))
        if not msb.wait_for_pitch_ready(pen)["matched"]:
            raise BullpenError("the pitcher never got ready after the pause")
    if step.get("swap"):
        swap_pitcher(pen, step["swap"])
    human_pitches = pen.read(A.PitcherAIInd_Current) == 0
    if human_pitches and do != "at_bat":
        if do not in ("take", "swing"):
            raise BullpenError(f"{do} needs the human batting, but the human's team is in the field")
        port = 1 - pen.read(A.BattingTeam, 4)   # with two humans, whoever is in the field
        if any(step.get(k) for k in ("pitch", "wait", "mound", "curve")):
            throw(pen, step, port)
        else:
            # A press during the new batter's walk-up is ignored, so press until the windup starts
            for _ in range(40):
                pen.press(port, ["A"], frames=3, stick=step.get("pitch_stick"))
                if pen.run(until=[cond(A.PitchThrown, 1)], frames=30, watch=_WATCH).get("matched"):
                    break
            else:
                raise BullpenError(f"the human's pitch never started after 40 presses of A "
                                   f"({msb.read_state(pen).short()})")
        do = "take"
    elif step.get("middle"):
        pen.write(A.AIPitchDownTheMiddle, 1)

    if do == "steal":
        when = step.get("when", "windup")
        if when != "pre":
            state = msb.WINDUP if when == "windup" else msb.IN_AIR
            r = pen.run(until=[cond(A.PitcherActionState, state)], frames=2000, watch=_WATCH)
            trace += r.get("trace", [])
            if step.get("delay"):
                trace += pen.run(frames=int(step["delay"]), watch=_WATCH).get("trace", [])
        pen.press(port, ["Y"], frames=3)
    elif do == "swing":
        if step.get("steal"):
            r = pen.run(until=[cond(A.PitcherActionState, msb.WINDUP)], frames=2000, watch=_WATCH)
            trace += r.get("trace", [])
            pen.press(port, ["Y"], frames=3)
        r = pen.run(until=[cond(A.PitcherActionState, msb.IN_AIR)], frames=2000, watch=_WATCH)
        trace += r.get("trace", [])
        delay = int(step.get("delay", 20))
        if delay > 0:
            trace += pen.run(frames=delay, watch=_WATCH).get("trace", [])
        buttons = [step.get("button", "A")] + (["R"] if step.get("star") else [])
        pen.press(port, buttons, frames=3, stick=step.get("stick"))
    elif do == "hit":
        if "goal" in step:
            swung, expected = batting.swing_for(pen, step["goal"], port=port)
            fielded["expected"] = expected.to_dict()
        else:
            swung = batting.swing(pen, port=port, **step["swing"])
        made = swung.to_dict()
        fielded["swing"] = {k: made[k] for k in (
            "contact", "contact_frame", "contact_type", "contact_absolute", "horizontal_angle",
            "vertical_angle", "horizontal_power", "star")}
    elif do == "bunt":
        batting.bunt(pen, port=port, pull_back=bool(step.get("pull_back")))
    elif do == "pickoff":
        # The CPU pitcher throws over when a per-pitch roll sets AIPickoffInd; set it instead of
        # waiting for the roll. With "lead" (default) the runners break at once and get caught.
        pen.write(A.AIPickoffInd, 1)
        if step.get("lead", True):
            pen.press(port, ["Y"], frames=3)
    elif do == "at_bat":
        watched, fielded = _at_bat(pen, step)
        trace += watched
    elif do != "take":
        raise BullpenError(f"unknown step {step}")

    if human_pitches and do != "at_bat" and step.get("field") is not None:   # _at_bat fields its own
        from . import fielding
        if fielding.wait_for_contact(pen):
            played = fielding.trace_play(pen, driver=fielding.GoodFielder(port, **step["field"]),
                                         watch=_WATCH)
            trace += played.watched
            fielded["throws"] = len(played.throws)

    if do == "pickoff":
        # No pitch is thrown: until the throw-over starts and the play is over
        r = pen.run(until=[cond(A.LiveBallReason, 1)], frames=2000, watch=_WATCH)
        trace += r.get("trace", [])
        if not r.get("matched"):
            raise BullpenError("the pitcher never threw over")
        r = pen.run(until=[cond(A.LiveBallReason, 0)], frames=6000, watch=_WATCH)
        trace += r.get("trace", [])
    elif do == "at_bat":
        r = pen.run(until=[cond(A.PitchThrown, 0), cond(A.PitcherActionState, msb.PRE_PITCH)],
                    frames=6000, watch=_WATCH)
        trace += r.get("trace", [])
    else:
        # Until the pitch (or steal) is over, then until the next pitch is ready or the game ends
        if "throws" not in fielded:
            r = pen.run(until=[cond(A.PitchThrown, 1)], frames=2000, watch=_WATCH)
            trace += r.get("trace", [])
        r = pen.run(until=[cond(A.PitchThrown, 0)], frames=6000, watch=_WATCH)
        trace += r.get("trace", [])
    r = pen.run(until=[cond(A.GameControlStateCurr, msb.END_OF_GAME), cond(A.GameControlStateCurr, msb.MVP),
                       cond(A.PitcherActionState, msb.PRE_PITCH)], frames=8000, watch=_WATCH)
    trace += r.get("trace", [])
    after = msb.read_state(pen)

    seen: dict[str, list] = {}
    for t in trace:
        seen.setdefault(_addr_name(t["addr"]), []).append(t["new"])
    contact = [msb.BALL_RESULT.get(v - 256 if v > 127 else v, v) for v in seen.get("ContactResult", [])]
    results = [msb.AT_BAT_RESULT.get(v, v) for v in seen.get("FinalResult", []) if v]
    return {
        "step": step,
        "before": before.short(),
        "after": after.short(),
        "contact": contact,
        "at_bat_results": results,
        "foul": "FOUL" in contact,
        "caught": "CAUGHT" in contact,
        "runs": (after.away_score + after.home_score) - (before.away_score + before.home_score),
        "outs_before": before.outs,
        "runner_outs": {k: v for k, v in seen.items() if k.endswith("OutType")},
        "steals": {k: v for k, v in seen.items() if k.endswith("Stealing")},
        # bases each runner (0 = batter) stood on during the play, in order
        "bases_seen": {k: v for k, v in seen.items() if k.endswith("CurrentBase")},
        "end_of_game_flag": 1 in seen.get("EndOfGameFlag", []),
        "game_over": game_over(pen),
        **({"hit" if do == "hit" else "fielding": fielded} if fielded else {}),
    }


def _at_bat(pen: Bullpen, step: dict) -> tuple[list[dict], dict]:
    """Both teams human: the fielding team's controller pitches, the batting team's swings, and
    a GoodFielder fields. Returns the watched changes during the play, and what the fielder did.

    step: {"do": "at_bat", "pitch": "curve" (a batting.pitch kind),
           "swing": {"contact_frame": 6, "kind": "slap", "direction": "pull", "aim": 100}
                    (batting.swing's arguments; "kind": "charge" holds A from the windup, and
                    "hit": [direction, launch angle, power] places the hit exactly),
                    or "bunt": {"aim": ...} (batting.bunt's),
                    or "batter": [[30, ["A"]], [32, []]] (the batter's inputs from the windup on, as in
                    "inputs" below, for a swing that comes too early or anything else out of time);
                    leave them all out to take,
           "field": {"throw_to": "FIRST", "hold": "runner 3 home"} (GoodFielder's; "hold" waits
                    for that runner to touch home, or "runner 0 first" for the batter to touch first,
                    before throwing), or
                    {"inputs": [[20, ["A"], [255, 128]], ...]}: only these inputs, each held from
                    that frame after contact until the next ([] lets go), or, with "steal" and no
                    swing, {"throw_to": "SECOND", "wild": [1.2, 0.5, -0.2]}: the catcher throws that
                    way and the ball leaves at that velocity. A pickoff's "wild" does the same,
           "run": [[30, ["Y"]], [33, []]] (the batting team's inputs, the same way: Y sends the
                    runners and X brings them back, all of them or the one the stick points at),
           "before": {"pitcher": [["RIGHT"], 30], "batter": [["LEFT"], 30]} (held before the pitch:
                    the pitcher along the mound, the batter in the box),
           "steal": true (the runners go as the windup starts, or that many frames into it: a
                    perfect steal is 1 to 14 frames before its 15th; "steal_stick" picks one),
           "pickoff": "FIRST" (no pitch: the pitcher throws over; "steal" sends the runners then,
                    and "run" and "field"'s inputs count from the throw),
           "curve": "left" or "right" (bends the pitch),
           "bobble": true (the first fielder to reach the ball drops it: the game's own chance of
                    it, BobbleArray, made certain for this play),
           "wait": 200 (frames to wait before pitching)}

    Boot To Match from ProjectRio-Modding e2d0cf6 on writes the HUD's outs during the load, so the
    first pitch after a Fast Reset boot can come at once. Older builds put the outs on the board
    180 frames after the start and skip them if a pitch comes first: on those, wait at least 190
    frames before the first pitch.
    """
    from . import fielding
    bat = pen.read(A.BattingTeam, 4)   # u32; 0 player 1's team: controller 1 (port 0)
    if step.get("wait"):
        pen.run(frames=int(step["wait"]))
    before = step.get("before", {})
    for port, who in ((1 - bat, "pitcher"), (bat, "batter")):
        if before.get(who):
            buttons, frames = before[who]
            pen.press(port, buttons, frames=frames)
    if before:
        pen.run(frames=max(frames for _, frames in before.values()) + 2)
    if "pickoff" in step:
        return _human_pickoff(pen, step, bat), {}
    # A charge holds A from the windup, before pitch() returns at the release
    charge = step.get("swing", {}).get("kind") == "charge"

    def on_windup() -> None:
        if step.get("steal"):
            if step["steal"] is not True:
                pen.run(frames=int(step["steal"]))
            pen.press(bat, ["Y"], frames=2, stick=step.get("steal_stick"))
            pen.run(frames=3)
        if charge:
            pen.pad(bat, buttons=["A"])
        fielding.script(pen, bat, step.get("batter", []))
    batting.pitch(pen, 1 - bat, step.get("pitch", "curve"), curve=step.get("curve"), on_windup=on_windup)
    if "bunt" in step:
        batting.bunt(pen, port=bat, **step["bunt"])
    elif "swing" in step:
        batting.swing(pen, port=bat, **step["swing"])
    elif "batter" not in step:
        field = step.get("field", {})
        if "wild" in field:
            return fielding.throw_away(pen, field["wild"], 1 - bat, field["throw_to"], watch=_WATCH), {}
        return [], {}
    if not fielding.wait_for_contact(pen):
        return [], {}
    field = dict(step.get("field", {}))
    hold = field.pop("hold", None)
    if hold is not None:
        _, runner, base = hold.split()   # "runner 3 home"
        field["hold_until"] = fielding.runner_touched(int(runner), ("first", "second", "third", "home").index(base) + 1)
    with fielding.certain_bobble(pen) if step.get("bobble") else nullcontext():
        if "inputs" in field:   # nothing to decide along the way, so nothing to stop for
            fielding.script(pen, 1 - bat, field["inputs"])
            fielding.script(pen, bat, step.get("run", []))
            over = [cond(A.PitchThrown, 0), cond(A.GameControlStateCurr, msb.LIVE_BALL, "!=")]
            last = max([s[0] for s in field["inputs"] + step.get("run", [])], default=0)
            r = pen.run(until=over, frames=max(last + 60, 300), watch=_WATCH)
            pen.pad_clear()
            trace = r.get("trace", [])
            if not r.get("matched"):   # nobody has picked the ball up, and nobody will: end the play
                trace += fielding.trace_play(pen, driver=fielding.GoodFielder(1 - bat, throw_to="SECOND"),
                                             max_frames=900, watch=_WATCH).watched
                trace += _check_over(pen, bat)
            return trace, {"inputs": True}
        drivers = [fielding.GoodFielder(1 - bat, **field)]
        if step.get("run"):
            drivers.append(fielding.Inputs(bat, step["run"]))
        played = fielding.trace_play(pen, driver=fielding.Both(drivers), fielders=True, watch=_WATCH)
        played.watched += _check_over(pen, bat)
    log = getattr(drivers[0], "log", fielding.FieldingLog())
    fielded = {"selected": log.selected, "held": log.held,
               "throws": [(t.frame, t.thrower.position, t.receiver.position if t.receiver else None)
                          for t in played.throws],
               "max_height": max((f.ball.pos[1] for f in played.frames), default=0.0)}
    return played.watched, fielded


def _check_over(pen: Bullpen, bat: int) -> list[dict]:
    """See that the play is over. A standoff, a fielder holding the ball while a runner waits off
    base, lasts until someone moves: send the runners on. Returns the changes watched meanwhile."""
    if pen.read(A.GameControlStateCurr) != msb.LIVE_BALL or not pen.read(A.PitchThrown):
        return []
    return _send_runners(pen, bat, [cond(A.PitchThrown, 0), cond(A.GameControlStateCurr, msb.LIVE_BALL, "!=")])


def _send_runners(pen: Bullpen, bat: int, over: list[dict]) -> list[dict]:
    trace: list = []
    for _ in range(40):
        pen.pad(bat, buttons=["Y"])
        trace += pen.run(frames=4, watch=_WATCH).get("trace", [])
        pen.pad_clear(bat)
        r = pen.run(until=over, frames=40, watch=_WATCH)
        trace += r.get("trace", [])
        if r.get("matched"):
            return trace
    raise BullpenError("the play never ended")


def _human_pickoff(pen: Bullpen, step: dict, bat: int) -> list[dict]:
    """The fielding team's controller throws over: B with the D-pad toward the base."""
    way = {"FIRST": "RIGHT", "SECOND": "UP", "THIRD": "LEFT"}[step["pickoff"]]
    if step.get("steal"):   # the runners break as the pitcher throws over
        pen.press(bat, ["Y"], frames=2, stick=step.get("steal_stick"))
    trace: list = []
    for _ in range(40):   # not in the first 90 frames of the scene
        pen.press(1 - bat, ["B", way], frames=2)
        r = pen.run(until=[cond(A.LiveBallReason, 0, "!=")], frames=10, watch=_WATCH)
        trace += r.get("trace", [])
        if r.get("matched"):
            break
    else:
        raise BullpenError("no pickoff: is there a runner on?")
    from . import fielding
    fielding.script(pen, 1 - bat, step.get("field", {}).get("inputs", []))
    fielding.script(pen, bat, step.get("run", []))
    if "wild" in step.get("field", {}):
        trace += fielding.throw_away(pen, step["field"]["wild"], watch=_WATCH)
    # A run that wins the game ends it with the pickoff's reason still set
    over = [cond(A.LiveBallReason, 0), cond(A.GameControlStateCurr, msb.END_OF_GAME),
            cond(A.GameControlStateCurr, msb.MVP)]
    r = pen.run(until=over, frames=1500, watch=_WATCH)
    trace += r.get("trace", [])
    pen.pad_clear()
    if not r.get("matched"):
        trace += _send_runners(pen, bat, over)
    return trace


def play_plan(pen: Bullpen, plan: list[dict], port: int = 0) -> list[dict]:
    from_menu = bool(plan) and plan[0].get("do") in ("menu_game", "mode")
    if not from_menu and pen.read(A.GameHasStarted) != 1:   # already started when it's played from a snapshot
        msb.wait_for_game_start(pen)
    outcomes = []
    for step in plan:
        if step.get("do") in NOT_PITCHES:
            outcomes.append(_leave(pen, step))
            continue
        if game_over(pen):
            break
        outcomes.append(play_step(pen, step, port))
    return outcomes


def finish_game(pen: Bullpen, max_pitches: int = 300, timeout_frames: int = 20000,
                middle: bool = True) -> Path:
    """Take pitches (or pitch, in the field) until the game ends, then run until the tracker writes
    the stat file. The CPU pitches down the middle unless middle=False, so the human's at bats end
    in three strikes. Extra innings need many pitches."""
    for _ in range(max_pitches):
        if left_game(pen) or game_over(pen):
            break
        play_step(pen, {"do": "take", "middle": middle})
    else:
        raise BullpenError("the game didn't end; is the human batting in the last inning, behind?")
    ran = 0
    while ran < timeout_frames:
        path = statfile.latest(pen.stat_files_dir)
        if path:
            return path
        pen.run(frames=300)
        ran += 300
    raise BullpenError("the game ended but no stat file was written")


def find_step(hud: str, prefix: list[dict], candidates: list[dict],
              want: Callable[[dict], bool], log_dir: Path | None = None,
              binary: Path | None = None, workers: int | None = None, **pen_args) -> tuple[dict, dict]:
    """Try candidates for the pitch after `prefix`, in parallel and all from the same moment (fork.py),
    until `want(outcome)`. The earliest candidate in the list that works wins among those tried.
    Returns (step, outcome). pen_args go to Bullpen, e.g. no_replays=True."""
    from .fork import Fork, default_workers

    def ready(pen: Bullpen) -> None:
        # Not Fork's own wait for the pitch: play_step waits too, and a wait runs a frame even when the
        # pitcher is ready, so a try would be a frame off from the replay and get other luck
        if game_over(pen):
            raise BullpenError("no pitch to search from")

    workers = max(1, min(workers or default_workers(), len(candidates)))
    with Fork(hud, prefix, workers=workers, binary=binary, log_dir=log_dir, until=ready,
              **pen_args) as fork:
        outcomes = fork.map(play_step, candidates, stop=want)
    for step, o in zip(candidates, outcomes):
        if isinstance(o, dict) and want(o):
            return step, o
    raise BullpenError("no candidate gave the play:\n" + "\n".join(
        f"{c}: {o}" if isinstance(o, BullpenError) else str((c, o["after"], o["contact"], o["at_bat_results"]))
        for c, o in zip(candidates, outcomes)))


def record(hud: str, plan: list[dict], log_dir: Path | None = None, keep_user_dir: Path | None = None,
           binary: Path | None = None, **pen_args) -> tuple[list[dict], dict, Path]:
    """Replay a plan from a fresh boot, finish the game and return (outcomes, stat file, path).
    pen_args go to Bullpen, e.g. no_replays=True."""
    if keep_user_dir:
        import shutil
        shutil.rmtree(Path(keep_user_dir), ignore_errors=True)
    pen = Bullpen(hud=hud, log_dir=log_dir, user_dir=keep_user_dir, **pen_args)
    if binary:
        pen.binary = Path(binary)
    with pen:
        outcomes = play_plan(pen, plan)
        path = finish_game(pen)
        time.sleep(0.2)
        stat = statfile.load(path)
    return outcomes, stat, path
