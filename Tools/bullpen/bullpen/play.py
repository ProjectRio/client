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
and "pause": true, to open and close the pause menu before the pitch ("pause_frames" long).

When the human's team is in the field the step pitches instead: A on controller 1, aimed with
"pitch_stick" if given, or "pitch": one of batting.PITCH_KINDS ("curve", "change-up", "slider",
"perfect", "over-charged", "star", "charged star") for that pitch (batting.pitch), with "curve":
"left" or "right" to bend it, "mound": -20 to walk 20 frames to the pitcher's D-pad left first (20
for right), and "wait": 30 to hold the ball that many frames. A CPU batter's choices are drawn at
set moments of the pitch, so each wait gives it other ones (tas.py searches them). "field":
{"throw_to": "FIRST"} fields the ball with a GoodFielder.

Because the emulator is deterministic (single core, fixed clock), the same HUD and plan replay the
same game. find_step() uses save states to try candidates for one pitch in a throwaway emulator, then
checks the one it found from a fresh boot, since a pitch from a save state can play out
differently; the plan it returns replays from a fresh boot for a clean stat file.
"""

from __future__ import annotations

import os
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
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


def pause(pen: Bullpen, port: int = 0, frames: int = 60) -> None:
    """Open the pause menu before the pitch, stay in it, and close it (START both times)."""
    for _ in range(10):
        pen.press(port, ["START"], frames=3)
        if pen.run(until=[cond(A.IsPaused, 0, "!=")], frames=30).get("matched"):
            break
    else:
        raise BullpenError("START didn't pause the game")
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
    human_pitches = pen.read(A.PitcherAIInd_Current) == 0
    if human_pitches and do != "at_bat":
        if do not in ("take", "swing"):
            raise BullpenError(f"{do} needs the human batting, but the human's team is in the field")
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

    if human_pitches and step.get("field") is not None:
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
        r = pen.run(until=[cond(A.PitchThrown, 0)], frames=6000, watch=_WATCH)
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
                    (batting.swing's arguments; "kind": "charge" holds A from the windup),
                    or "bunt": {"aim": ...} (batting.bunt's);
                    leave both out to take,
           "field": {"throw_to": "FIRST", "hold": "runner 3 home"} (GoodFielder's; "hold" waits
                    for that runner to touch home before throwing),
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
    # A charge holds A from the windup, before pitch() returns at the release
    charge = step.get("swing", {}).get("kind") == "charge"
    on_windup = (lambda: pen.pad(bat, buttons=["A"])) if charge else None
    batting.pitch(pen, 1 - bat, step.get("pitch", "curve"), on_windup=on_windup)
    if "bunt" in step:
        batting.bunt(pen, port=bat, **step["bunt"])
    elif "swing" in step:
        batting.swing(pen, port=bat, **step["swing"])
    else:
        return [], {}
    if not fielding.wait_for_contact(pen):
        return [], {}
    field = dict(step.get("field", {}))
    hold = field.pop("hold", None)
    if hold is not None:
        runner = int(hold.split()[1])   # "runner 3 home"
        field["hold_until"] = fielding.runner_touched(runner, 4)
    driver = fielding.GoodFielder(1 - bat, **field)
    played = fielding.trace_play(pen, driver=driver, fielders=True, watch=_WATCH)
    fielded = {"selected": driver.log.selected, "held": driver.log.held,
               "throws": [(t.frame, t.thrower.position, t.receiver.position if t.receiver else None)
                          for t in played.throws],
               "max_height": max((f.ball.pos[1] for f in played.frames), default=0.0)}
    return played.watched, fielded


def play_plan(pen: Bullpen, plan: list[dict], port: int = 0) -> list[dict]:
    msb.wait_for_game_start(pen)
    outcomes = []
    for step in plan:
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
        if game_over(pen):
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
              binary: Path | None = None, workers: int | None = None) -> tuple[dict, dict]:
    """Try candidates for the pitch after `prefix`, from a save state, until `want(outcome)`.

    Runs in throwaway emulators, since loading states confuses the stat tracker: `workers` of
    them (default: half the CPU cores), each trying every workers-th candidate; the earliest
    candidate in the list that works wins among those tried. A fresh boot always plays out the
    same, and so should a pitch tried from a save state, but a step is only returned once a fresh
    boot, playing prefix and step the way a recording does, gives the play too.
    Returns (step, outcome).
    """
    left = list(candidates)
    while left:
        step, outcome = _find_from_state(hud, prefix, left, want, log_dir, binary, workers)
        fresh = _replay_fresh(hud, prefix + [step], log_dir, binary)
        if fresh and want(fresh):
            return step, fresh
        left.remove(step)
    raise BullpenError("no candidate gave the play from a fresh boot")


def _replay_fresh(hud: str, plan: list[dict], log_dir: Path | None, binary: Path | None) -> dict | None:
    """The last step's outcome, playing plan from a fresh boot."""
    pen = Bullpen(hud=hud, log_dir=Path(log_dir) / "search-verify" if log_dir else None)
    if binary:
        pen.binary = Path(binary)
    with pen:
        outcomes = play_plan(pen, plan)
    return outcomes[-1] if len(outcomes) == len(plan) else None


def _find_from_state(hud: str, prefix: list[dict], candidates: list[dict],
                     want: Callable[[dict], bool], log_dir: Path | None,
                     binary: Path | None, workers: int | None) -> tuple[dict, dict]:
    workers = max(1, min(workers or default_workers(), len(candidates)))
    found: dict[int, tuple[dict, dict]] = {}
    tried: list = []
    stop = threading.Event()
    lock = threading.Lock()

    def work(w: int) -> None:
        mine = list(range(w, len(candidates), workers))
        with tempfile.TemporaryDirectory(prefix="bullpen-search-") as tmp:
            pen = Bullpen(hud=hud, log_dir=Path(log_dir) / f"search-{w}" if log_dir else None)
            if binary:
                pen.binary = Path(binary)
            with pen:
                play_plan(pen, prefix)
                # Saved before the wait for the pitch, which play_step does: it runs a frame even
                # when the pitcher is ready, and a try has to run the same frames as the replay
                if game_over(pen):
                    raise BullpenError("no pitch to search from")
                state_path = Path(tmp) / "search.sav"
                pen.save_state(state_path)
                for i in mine:
                    if stop.is_set():
                        return
                    pen.load_state(state_path)
                    outcome = play_step(pen, candidates[i])
                    with lock:
                        tried.append((candidates[i], outcome["after"], outcome["contact"],
                                      outcome["at_bat_results"]))
                    if want(outcome):
                        with lock:
                            found[i] = (candidates[i], outcome)
                        stop.set()
                        return

    with ThreadPoolExecutor(workers) as pool:
        for f in [pool.submit(work, w) for w in range(workers)]:
            f.result()
    if found:
        return found[min(found)]
    raise BullpenError("no candidate gave the play:\n" + "\n".join(map(str, tried)))


def default_workers() -> int:
    return int(os.environ.get("BULLPEN_WORKERS", max(1, (os.cpu_count() or 2) // 2)))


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
