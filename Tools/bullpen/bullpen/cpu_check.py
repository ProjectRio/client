"""Checks the CPU's levels and CPU vs. CPU games, from the first pitch to the stat file.

    python -m bullpen.cpu_check --binary Binary/x64/DolphinNoGUI.exe --out cpu
    python -m bullpen.cpu_check --binary ... --out cpu --case resume --case quit

quick_match.py checks that these games start right. This plays them:

  games     CPU vs. CPU games played to the end with nobody touching a controller. Before every pitch, the
            batter and the pitcher have to be the CPU's, each at its own team's level. Then the stat file
            has to have the right levels, pass the answer key, and not be uploaded.
  person    A person's team never gets a level, in the stat file or hud.json, whichever side they're on.
  auto      Nor does a person who leaves batting, pitching, running and fielding to the game.
  resume    Fast Reset, from the top and the bottom of an inning, keeps the levels and who the CPU plays for.
  old-hud   A hud.json from before the levels were recorded resumes as it did: at Normal.
  buttons   Nobody can join in: pressing everything during the pitches changes nothing in the game.
  quit      Whether a CPU vs. CPU game can be paused, which is how a player quits. The game only lets a
            person's team pause, so this says what happens instead of passing or failing it.
  next      After a CPU vs. CPU game, the next one from the menus is an ordinary game, and Challenge opens.
  refusals  Levels past Weak, and the CPU playing only player 1's team, are refused.
  lobby     In netplay both teams are people's, whatever levels Quick Match's settings hold.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import traceback
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import answer_key, menus, msb, play, quick_match as qm, statfile
from .client import Bullpen, BullpenError
from .draft import CPU_LEVELS, CPU_VS_CPU, MATCH_CODE, Settings
from .msb import A, cond
from .netplay import NetPlay

CONTROL_OPTIONS = qm.INNING_SETTINGS + 7       # GameControlOptions[4], 7 bytes each: auto batting, pitching, running, fielding
SIDES = ("Away", "Home")
GAMES = {
    "weak-special": Settings(0, 3, player1_cpu_level=3, player2_cpu_level=0),
    "special-weak-home": Settings(4, 3, player1_is_home=True, player1_cpu_level=0, player2_cpu_level=3),
    "strong-normal-home": Settings(5, 1, star_skills=False, mercy=False, player1_is_home=True, player1_cpu_level=1,
                                   player2_cpu_level=2),
    "normal-9-innings": Settings(3, 9, mercy=False, player1_cpu_level=2, player2_cpu_level=2),
}


def by_side(s: Settings) -> list[int | None]:
    """The CPU's levels, away then home."""
    return list(s.cpu_levels[::-1] if s.player1_is_home else s.cpu_levels)


class Checks:
    def __init__(self, binary: Path | None, out: Path) -> None:
        self.binary, self.out = binary, out
        self.rows: list[tuple[str, bool]] = []

    def check(self, name: str, bad: list[str], detail: str = "") -> None:
        self.rows.append((name, not bad))
        print(f"{'FAIL' if bad else 'PASS'}  {name}{': ' + detail if detail else ''}"
              + "".join(f"\n        {b}{f' ({n} times)' if n > 1 else ''}" for b, n in list(Counter(bad).items())[:12]), flush=True)

    def note(self, name: str, text: str) -> None:
        print(f"NOTE  {name}: {text}", flush=True)

    def _options(self, name: str) -> dict:
        folder = self.out / name
        shutil.rmtree(folder, ignore_errors=True)
        return dict(log_dir=folder, reply_timeout=120, **({"binary": self.binary} if self.binary else {}))

    def start(self, name: str, s: Settings, seed: int = 21, **options) -> Bullpen:
        teams = qm.drafted_teams(seed, 0, 9)
        kw = self._options(name)
        return Bullpen(**kw, **options, extra_args=qm.quick_args(kw["log_dir"], *teams, s))

    def resume(self, name: str, hud: Path, **options) -> Bullpen:
        return Bullpen(**self._options(name), hud=str(hud), **options)


def look(pen: Bullpen, want: list[int | None]) -> list[str]:
    """What's wrong with who plays, and how well, before this pitch."""
    half = pen.read(A.HalfInning)
    bad = qm.check_cpu_levels(qm.cpu_levels(pen), want, half)
    who = {"batter": (pen.read(A.BatterAIInd_Current), want[half]), "pitcher": (pen.read(A.PitcherAIInd_Current), want[half ^ 1])}
    bad += [f"the {name} is {'the CPU' if cpu else 'a person'}'s" for name, (cpu, level) in who.items()
            if cpu != int(level is not None)]
    return bad


def next_pitch(pen: Bullpen) -> bool:
    """With no input: this pitch, or a pickoff instead of it, and on to the next. False once the game is over."""
    over = [cond(A.GameControlStateCurr, msb.END_OF_GAME), cond(A.GameControlStateCurr, msb.MVP)]
    pen.run(until=[cond(A.PitchThrown, 1), cond(A.LiveBallReason, 1), *over], frames=4000)
    pen.run(until=[cond(A.PitchThrown, 0), *over], frames=8000)
    pen.run(until=[cond(A.LiveBallReason, 0), *over], frames=8000)
    r = pen.run(until=[cond(A.PitcherActionState, msb.PRE_PITCH), *over], frames=12000)
    if not r.get("matched"):
        raise BullpenError(f"the game stopped by itself: {msb.read_state(pen).short()}")
    return not play.game_over(pen)


def recorded(stat: dict) -> list:
    return [stat.get(f"{side} CPU Level", "missing") for side in SIDES]


def hud_file(pen: Bullpen, name: str = "hud.json") -> Path:
    """The first is written during the first pitch."""
    return next(p for p in Path(pen.user_dir).rglob(name) if p.parent.name.lower() == "hudfiles")


def _not_uploaded(folder: Path) -> list[str]:
    """The client never uploads a game with the CPU in it. It says what it saw each time it decides."""
    seen = re.findall(r"Checking game submission.*?cpuInGame=(\d)", (folder / "emulator_stdout.log").read_text(errors="replace"))
    return [] if set(seen) == {"1"} else [f"whether the CPU is in the game, for uploading it: {seen or 'never checked'}"]


def _game(c: Checks, name: str) -> None:
    s = GAMES[name]
    want = by_side(s)
    with c.start(f"game-{name}", s) as pen:
        msb.wait_for_game_start(pen, 9000)
        msb.wait_for_pitch_ready(pen)
        bad, pitches, halves = [], 0, set()
        while pitches < 1500:
            bad += look(pen, want)
            halves.add(pen.read(A.HalfInning))
            pitches += 1
            if not next_pitch(pen):
                break
        else:
            bad.append("the game never ended")
        c.check(f"games: {name}, before every pitch", bad, f"{pitches} pitches")
        path = None
        for _ in range(80):
            path = statfile.latest(pen.stat_files_dir)
            if path:
                break
            pen.run(frames=300)
        if not path:
            c.check(f"games: {name}, stat file", ["none was written"])
            return
        log = answer_key.read_game_log(pen)
        frame = pen.status()["frame"]
        left = pen.run(until=[cond(A.LoadedRel, menus.REL_MAIN_MENU, size=2)], frames=5000).get("matched")
        c.note(f"games: {name}", f"with no input it {'went back to the main menu' if left else 'stayed on the results'}"
               f" ({pen.status()['frame'] - frame} frames)")
    text = path.read_text(encoding="utf-8")
    stat = json.loads(text)
    raw = json.loads(statfile.latest(path.parent, decoded=False).read_text(encoding="utf-8"))
    bad = [str(p) for p in answer_key.check_text(text, log)]
    c.check(f"games: {name}, answer key", bad, f"{stat['Away Score']}-{stat['Home Score']}, {len(stat['Events'])} events")
    names = [CPU_LEVELS[level] for level in want]
    bad = [f"{what} levels are {got}, want {expected}" for what, got, expected in
           (("decoded", recorded(stat), names), ("encoded", recorded(raw), want)) if got != expected]
    bad += _not_uploaded(c.out / f"game-{name}")
    c.check(f"games: {name}, stat file", bad, f"{names}, players {stat['Away Player']} and {stat['Home Player']}")


def case_games(c: Checks) -> None:
    for name in GAMES:
        _game(c, name)


def case_person(c: Checks) -> None:
    for s in (Settings(1, 3, player2_cpu_level=0), Settings(1, 3, player1_is_home=True, player2_cpu_level=3), Settings(1, 3)):
        want = by_side(s)
        name = "-".join("person" if level is None else CPU_LEVELS[level].lower() for level in want)
        with c.start(f"person-{name}", s) as pen:
            msb.wait_for_game_start(pen, 9000)
            msb.wait_for_pitch_ready(pen)
            bad = look(pen, want)
            play.play_step(pen, {"do": "take"})
            hud = json.loads(hud_file(pen).read_text())
            text = json.loads(hud_file(pen, "decoded.hud.json").read_text())
            names = [None if level is None else CPU_LEVELS[level] for level in want]
            for what, got, expected in (("stat file", pen.stats(decoded=False), want), ("decoded stat file", pen.stats(), names),
                                        ("hud.json", hud, want), ("decoded.hud.json", text, names)):
                if recorded(got) != expected:
                    bad.append(f"{what} levels are {recorded(got)}, want {expected}")
        c.check(f"person: {name}", bad)


def case_auto(c: Checks) -> None:
    with c.start("auto", Settings(1, 3), paused=True) as pen:
        # Once the match is set up, but before it loads
        pen.run(until=[cond(A.LoadedRel, menus.REL_GAME, size=2)], frames=9000)
        for port in (0, 1):
            pen.write(CONTROL_OPTIONS + 7 * port, 0x01010101, 4)
        msb.wait_for_game_start(pen, 9000)
        msb.wait_for_pitch_ready(pen)
        auto = (pen.read(A.BatterAIInd_Current), pen.read(A.PitcherAIInd_Current))
        bad = [] if auto == (1, 1) else [f"the auto options aren't on: {auto}"]
        cpu = pen.read(A.TeamIsCPU, count=2)
        bad += [] if list(cpu) == [0, 0] else [f"the teams became the CPU's: {cpu}"]
        got = recorded(pen.stats(decoded=False))
        bad += [] if got == [None, None] else [f"the levels are {got}"]
    c.check("auto: two people with every auto option on", bad)


def _situation(pen: Bullpen) -> str:
    s = msb.read_state(pen)
    return f"{s.half} {s.inning}, {s.away_score}-{s.home_score}, {s.outs} out, {s.balls}-{s.strikes}"


def _play_to(c: Checks, name: str, s: Settings, half: int, pitches: int = 3) -> tuple[Path, str]:
    """A game left partway, a few pitches into this half inning: its hud.json, and where that says it was,
    which can be the pitch before."""
    with c.start(name, s) as pen:
        msb.wait_for_game_start(pen, 9000)
        msb.wait_for_pitch_ready(pen)
        while pen.read(A.HalfInning) != half:
            if s.player1_cpu_level is None:
                pen.write(A.Outs, 2)
                play.play_step(pen, {"do": "take", "middle": True})
            else:
                next_pitch(pen)
            msb.wait_for_pitch_ready(pen)
        for _ in range(pitches):
            if s.player1_cpu_level is None:
                play.play_step(pen, {"do": "take"})
            else:
                next_pitch(pen)
        msb.wait_for_pitch_ready(pen)
        kept = c.out / name / "kept-hud.json"
        shutil.copy(hud_file(pen), kept)
        h = json.loads(kept.read_text())
        return kept, (f"{('top', 'bottom')[h['Half Inning']]} {h['Inning']}, {h['Away Score']}-{h['Home Score']}, {h['Outs']} out, "
                      f"{h['Balls']}-{h['Strikes']}")


def case_resume(c: Checks) -> None:
    cases = {
        "cpus-top": (Settings(2, 5, player1_cpu_level=3, player2_cpu_level=0), 0),
        "cpus-bottom": (Settings(2, 5, player1_cpu_level=3, player2_cpu_level=0), 1),
        "cpus-bottom-home": (Settings(3, 5, player1_is_home=True, player1_cpu_level=1, player2_cpu_level=2), 1),
        "person-top": (Settings(1, 5, player2_cpu_level=0), 0),
        "person-top-home": (Settings(1, 5, player1_is_home=True, player2_cpu_level=1), 0),
        "person-bottom": (Settings(1, 5, player2_cpu_level=3), 1),
    }
    for name, (s, half) in cases.items():
        want = by_side(s)
        hud, left = _play_to(c, f"resume-{name}-a", s, half)
        with c.resume(f"resume-{name}-b", hud) as pen:
            msb.wait_for_game_start(pen, 9000)
            msb.wait_for_pitch_ready(pen)
            at = _situation(pen)
            bad = [] if at == left else [f"it resumed at {at}, but hud.json says {left}"]
            bad += look(pen, want)
            stat = pen.stats(decoded=False)
            if recorded(stat) != want or stat["Loaded from HUD"] != 1:
                bad.append(f"levels {recorded(stat)}, Loaded from HUD {stat['Loaded from HUD']}")
            if s.player1_cpu_level is not None:
                pitches = 0
                while pitches < 15 and next_pitch(pen):
                    bad += look(pen, want)
                    pitches += 1
        c.check(f"resume: {name}", bad, left)


def case_old_hud(c: Checks) -> None:
    s = Settings(1, 5, player2_cpu_level=0)
    hud, left = _play_to(c, "old-hud-a", s, 0)
    old = json.loads(hud.read_text())
    for side in SIDES:
        del old[f"{side} CPU Level"]
    hud.write_text(json.dumps(old))
    with c.resume("old-hud-b", hud) as pen:
        msb.wait_for_game_start(pen, 9000)
        msb.wait_for_pitch_ready(pen)
        bad = look(pen, [None, 2])
        if _situation(pen) != left:
            bad.append(f"it resumed at {_situation(pen)}, but hud.json says {left}")
    c.check("old-hud: resumes against the CPU at Normal", bad, left)


def case_buttons(c: Checks) -> None:
    def pitches(press: bool) -> list[str]:
        seen = []
        with c.start(f"buttons-{press}", Settings(0, 3, player1_cpu_level=1, player2_cpu_level=1)) as pen:
            msb.wait_for_game_start(pen, 9000)
            msb.wait_for_pitch_ready(pen)
            for _ in range(12):
                pen.run(until=[cond(A.PitchThrown, 1)], frames=4000)
                if press:
                    # Only while the pitch is live: between plays A skips a scene, which moves the luck along
                    for port in (0, 1):
                        pen.press(port, ["A", "B", "Y", "R"], frames=3, stick=[255, 128])
                    pen.run(frames=30)
                else:
                    pen.run(frames=30)
                pen.run(until=[cond(A.PitchThrown, 0)], frames=8000)
                pen.run(until=[cond(A.PitcherActionState, msb.PRE_PITCH)], frames=12000)
                seen.append(f"frame {pen.status()['frame']}: {msb.read_state(pen).short()}")
        return seen
    without, with_buttons = pitches(False), pitches(True)
    bad = [f"{a}\n          with buttons {b}" for a, b in zip(without, with_buttons) if a != b][:1]
    c.check("buttons: pressing them during 12 pitches changes nothing", bad, without[-1])


def _pauses(c: Checks, name: str, s: Settings) -> list[int]:
    """The controllers whose START pauses the game before a pitch."""
    paused = []
    for port in (0, 1):
        with c.start(f"{name}-{port + 1}", s) as pen:
            msb.wait_for_game_start(pen, 9000)
            msb.wait_for_pitch_ready(pen)
            for _ in range(3):      # before each of three pitches
                while pen.read(A.PitcherActionState) == msb.PRE_PITCH and not pen.read(A.IsPaused):
                    pen.press(port, ["START"], frames=2)
                    pen.run(until=[cond(A.IsPaused, 1)], frames=6)
                if pen.read(A.IsPaused):
                    paused.append(port + 1)
                    break
                next_pitch(pen)
    return paused


def case_quit(c: Checks) -> None:
    person = _pauses(c, "quit-person", Settings(0, 3, player2_cpu_level=2))
    c.check("quit: START pauses a person's game against the CPU", [] if person == [1] else [f"from controllers {person}"])
    cpus = _pauses(c, "quit-cpus", Settings(0, 3, player1_cpu_level=2, player2_cpu_level=2))
    c.note("quit", f"START pauses a CPU vs. CPU game from controllers {cpus}" if cpus else
           "START doesn't pause a CPU vs. CPU game from controller 1 or 2, so it can't be quit from the pause menu")


def case_next(c: Checks) -> None:
    with c.start("next", Settings(0, 1, player1_cpu_level=3, player2_cpu_level=0)) as pen:
        msb.wait_for_game_start(pen, 9000)
        msb.wait_for_pitch_ready(pen)
        while next_pitch(pen):
            pass
        for _ in range(400):
            if pen.read(A.LoadedRel, 2) == menus.REL_MAIN_MENU:
                break
            menus._press(pen, 0, ["A"], wait=30)
        menus.wait_for_main_menu(pen)
        game = menus.start_exhibition(pen)
        bad = [] if list(game.team_is_cpu) == [0, 1] else [f"the next game's CPU teams are {game.team_is_cpu}"]
        levels = recorded(pen.stats(decoded=False))
        if sorted(levels, key=str) != [3, None]:       # the menus start on Weak
            bad.append(f"its levels are {levels}, want one Weak and one null")
        if pen.stats(decoded=False)["Loaded from HUD"] != 0:
            bad.append("it's marked as loaded from a HUD")
        menus.quit_to_main_menu(pen)
        c.check("next: a game from the menus", bad)
    with c.start("next-challenge", Settings(0, 1, player1_cpu_level=3, player2_cpu_level=0)) as pen:
        msb.wait_for_game_start(pen, 9000)
        msb.wait_for_pitch_ready(pen)
        while next_pitch(pen):
            pass
        for _ in range(400):
            if pen.read(A.LoadedRel, 2) == menus.REL_MAIN_MENU:
                break
            menus._press(pen, 0, ["A"], wait=30)
        menus.wait_for_main_menu(pen)
        before = pen.read(MATCH_CODE)
        menus.main_menu(pen, "challenge")
        pen.run(until=[cond(menus.GAME_MODE, 5)], frames=600)
        pen.run(frames=60)
        after, mode = pen.read(MATCH_CODE), menus.GAME_TYPE.get(pen.read(menus.GAME_MODE))
        bad = [] if mode == "challenge" else [f"Challenge never opened: {mode}"]
        bad += ["Challenge still has the CPU playing both teams"] if after == CPU_VS_CPU else []
        c.check("next: Challenge", bad, f"the match code was {before} on the main menu, then {after}")


def case_refusals(c: Checks) -> None:
    for name, s in {"level 4": Settings(player2_cpu_level=4), "player 1 level 4": Settings(player1_cpu_level=4, player2_cpu_level=1),
                    "only player 1": Settings(player1_cpu_level=2)}.items():
        try:
            with c.start(f"refuse-{name.replace(' ', '-')}", s):
                bad = ["it started"]
        except BullpenError as err:
            bad = [] if "refused" in str(err) else [str(err)[:300]]
        c.check(f"refusals: {name}", bad)


def case_lobby(c: Checks) -> None:
    s = Settings(4, 3, player1_cpu_level=3, player2_cpu_level=0)
    kw = c._options("lobby")
    args = qm.quick_args(kw["log_dir"], *qm.drafted_teams(21, 0, 9), s)
    with NetPlay(quick_match=Path(args[1]), **kw) as net:
        msb.wait_for_game_start(net, 9000)
        msb.wait_for_pitch_ready(net)
        states = net.both(qm.first_pitch)
        bad = [] if states[0] == states[1] else ["the two sides differ"]
        for state in states:
            if list(state["team is CPU"]) != [0, 0] or state["recorded CPU levels"] != [None, None]:
                bad.append(f"CPU teams {state['team is CPU']}, levels {state['recorded CPU levels']}")
    c.check("lobby: both teams are people's", bad)


CASES = {"games": case_games, "person": case_person, "auto": case_auto, "resume": case_resume, "old-hud": case_old_hud,
         "buttons": case_buttons, "quit": case_quit, "next": case_next, "refusals": case_refusals, "lobby": case_lobby}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--binary", type=Path, help="the emulator to test (default: BULLPEN_BINARY)")
    ap.add_argument("--out", type=Path, default=Path("bullpen-cpu"))
    ap.add_argument("--case", action="append", choices=sorted(CASES), help="run only these")
    ap.add_argument("--workers", type=int, default=3)
    args = ap.parse_args(argv)
    c = Checks(args.binary, args.out)
    jobs = {name: case for name, case in CASES.items() if not args.case or name in args.case}
    if "games" in jobs:     # the longest, so each runs by itself
        del jobs["games"]
        jobs = {**{f"games: {game}": lambda c, game=game: _game(c, game) for game in reversed(GAMES)}, **jobs}

    def run(job):
        name, case = job
        try:
            case(c)
        except Exception as err:    # a case that can't run is a failure, and the rest still run
            c.check(name, [f"{type(err).__name__}: {err}", traceback.format_exc()[-700:]])

    with ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(run, jobs.items()))
    failed = sum(not ok for _, ok in c.rows)
    print(f"\n{len(c.rows) - failed} of {len(c.rows)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
