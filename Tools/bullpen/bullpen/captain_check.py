"""Checks games with teams that have no captain, from the first pitch to the stat file.

    python -m bullpen.captain_check --binary Binary/x64/DolphinNoGUI.exe --out captains

quick_match.py checks that these games start as they do on the menus. This plays them. The game always
has a captain, so on a team without one the first player without captain star moves stands in:

  games     CPU vs. CPU games with no captains, played to the end. The stand-in is the same before every
            pitch, and the stat file passes the answer key and marks that player as captain.
  stars     A captain's star swing and star pitch cost less for the captain. Nobody gets that on a team
            without one, not even the first in the order.
  resume    Fast Reset from the top and the bottom of an inning, with a person or the CPU, brings back the
            same teams, logos and stand-ins, and the game plays on.
  next      After one of these games, the next from the menus has its captains.
  refusals  Rosters the client shouldn't take: no logo and chemistry character, one who can't captain, one
            who's on the team, and a captain on a team that says it has none.
  lobby     The same over netplay: both sides start the same match and stay together.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import answer_key, batting, cpu_check, draft, menus, msb, play, quick_match as qm, statfile
from .client import Bullpen, BullpenError
from .cpu_check import SIDES, hud_file, next_pitch
from .draft import Settings
from .msb import A
from .netplay import NetPlay

CAPTAIN_PLACE = msb.G_GAMELOGIC + 0xF4   # g_GameLogic.Team_CaptainRosterLoc, s32[2], by player
MARIO, LUIGI = 0, 1
CASE = {name.removeprefix("no-captain-"): case for name, case in qm.no_captain_cases().items()}


class Checks(cpu_check.Checks):
    def begin(self, name: str, case, **options) -> Bullpen:
        kw = self._options(name)
        return Bullpen(**kw, **options, extra_args=qm.quick_args(kw["log_dir"], *case))


def ready(pen: Bullpen) -> None:
    msb.wait_for_game_start(pen, 9000)
    msb.wait_for_pitch_ready(pen)


def places(case) -> list[int]:
    return [draft.captain_place(team["Players"]) for team in case[:2]]


def recorded_captains(stat: dict) -> list[list[int]]:
    """Who the stat file or hud.json marks as captain, away then home."""
    return [[i for i in range(9) if stat[f"{side} Roster {i}"]["Captain"]] for side in SIDES] if "Away Roster 0" in stat else \
        [[int(p["RosterID"]) for p in stat["Character Game Stats"].values() if int(p["Team"]) == t and p["Captain"]] for t in (0, 1)]


def by_side(pair, s: Settings) -> list:
    return list(pair[::-1] if s.player1_is_home else pair)


def _game(c: Checks, name: str, case) -> None:
    want = places(case)
    with c.begin(f"game-{name}", case) as pen:
        ready(pen)
        bad, pitches = qm.check(qm.first_pitch(pen), *case), 0
        while pitches < 1000:
            got = list(pen.read(CAPTAIN_PLACE, 4, count=2))
            bad += [] if got == want else [f"the stand-ins are in places {got}, want {want}"]
            pitches += 1
            if not next_pitch(pen):
                break
        else:
            bad.append("the game never ended")
        path = None
        for _ in range(80):
            path = statfile.latest(pen.stat_files_dir)
            if path:
                break
            pen.run(frames=300)
        c.check(f"games: {name}, before every pitch", bad, f"{pitches} pitches")
        if not path:
            c.check(f"games: {name}, stat file", ["none was written"])
            return
        log = answer_key.read_game_log(pen)
    text = path.read_text(encoding="utf-8")
    stat = json.loads(text)
    bad = [str(p) for p in answer_key.check_text(text, log)]
    captains, expected = recorded_captains(stat), [[p] for p in by_side(want, case[2])]
    bad += [] if captains == expected else [f"the stat file's captains are {captains}, want {expected}"]
    c.check(f"games: {name}, stat file", bad, f"{stat['Away Score']}-{stat['Home Score']}, {len(stat['Events'])} events")


GAMES = {
    "both": (*CASE["both"][:2], Settings(0, 3, player1_cpu_level=1, player2_cpu_level=1)),
    "one-home": (*CASE["one"][:2], Settings(3, 3, player1_is_home=True, player1_cpu_level=0, player2_cpu_level=2)),
}


def case_stars(c: Checks) -> None:
    others = [7, 8, 14, 15, 18, 28, 37, 38]
    nobody = CASE["both"][1]
    slot = [MARIO, *others]
    teams = {
        "captain": qm.roster(slot, 0, name="Captain"),
        "no captain": qm.roster(slot, None, name="Nobody", logo_and_chemistry=LUIGI),
    }
    spent = {}
    for name, team in teams.items():
        with c.begin(f"stars-swing-{name.replace(' ', '-')}", (team, nobody, Settings(0, 3, player2_cpu_level=2))) as pen:
            ready(pen)
            pen.write(batting.TEAM_STARS, 0x0505, 2)
            s = batting.swing(pen, 6, star=True, middle=True, aim=80)     # a perfect charge would be a moon shot
            msb.wait_for_pitch_over(pen)
            spent[name, "swing"] = (s.star and s.contact, 5 - pen.read(batting.TEAM_STARS))
        # In the field, the leadoff hitter is the pitcher
        with c.begin(f"stars-pitch-{name.replace(' ', '-')}", (team, nobody, Settings(0, 3, player1_is_home=True))) as pen:
            ready(pen)
            pen.write(batting.TEAM_STARS, 0x0505, 2)
            p = batting.pitch(pen, 0, "star")
            spent[name, "pitch"] = (p.star and p.star_type != "none", p.stars_before - p.stars_after)
    for what in ("swing", "pitch"):
        (did_a, captain), (did_b, other) = spent["captain", what], spent["no captain", what]
        bad = [] if did_a and did_b else [f"it wasn't a captain's star {what}: {spent}"]
        bad += [] if 0 < captain < other else ["the team with no captain got the captain's price"]
        c.check(f"stars: Mario's star {what}", bad, f"{captain} as captain, {other} on a team with no captain")


def _hud_state(hud: dict) -> dict:
    return {side: {"logo": hud[f"{side} Logo"], "lineup": [
        (p["CharID"], p["Fielding Position"], p["Batting Hand"], p["Fielding Hand"], p["Superstar"], p["Captain"])
        for p in (hud[f"{side} Roster {i}"] for i in range(9))]} for side in SIDES}


def _resume(c: Checks, name: str, case, half: int) -> None:
    s = case[2]
    cpus = s.player1_cpu_level is not None
    with c.begin(f"resume-{name}-a", case) as pen:
        ready(pen)
        while pen.read(A.HalfInning) != half:
            if cpus:
                next_pitch(pen)
            else:
                pen.write(A.Outs, 2)
                play.play_step(pen, {"do": "take", "middle": True})
            msb.wait_for_pitch_ready(pen)
        for _ in range(3):
            next_pitch(pen) if cpus else play.play_step(pen, {"do": "take"})
        msb.wait_for_pitch_ready(pen)
        kept = c.out / f"resume-{name}-a" / "kept-hud.json"
        shutil.copy(hud_file(pen), kept)
    old = json.loads(kept.read_text())
    with c.resume(f"resume-{name}-b", kept) as pen:
        ready(pen)
        state = qm._json(qm.first_pitch(pen))
        bad = []
        # The HUD's teams are by side, and Fast Reset's players needn't be the same way round
        sides = [state["lineups"][:9], state["lineups"][9:]]
        for t, side in enumerate(SIDES):
            chars = [[p[0], p[2], p[3]] for p in _hud_state(old)[side]["lineup"]]
            if chars not in sides:
                bad.append(f"the {side.lower()} lineup isn't on the field")
        if state["logos"] != [old["Away Logo"], old["Home Logo"]]:
            bad.append(f"the logos are {state['logos']}, want {old['Away Logo']} and {old['Home Logo']}")
        if state["stadium id"] != old["StadiumID"]:
            bad.append(f"the stadium is {state['stadium id']}, want {old['StadiumID']}")
        got = (state["inning"], state["score"], state["count"])
        want = ([old["Inning"], old["Half Inning"]], [old["Away Score"], old["Home Score"]], [old["Balls"], old["Strikes"], old["Outs"]])
        if list(got) != [list(x) for x in want]:
            bad.append(f"it resumed at {got}, want {want}")
        for _ in range(8):
            next_pitch(pen) if cpus else play.play_step(pen, {"do": "take"})
        new = json.loads(hud_file(pen).read_text())
        for side in SIDES:
            if (a := _hud_state(old)[side]) != (b := _hud_state(new)[side]):
                bad.append(f"the {side.lower()} team in hud.json was {a}, and is now {b}")
        captains = recorded_captains(new)
        if captains != [[p] for p in by_side(places(case), s)]:
            bad.append(f"the captains are {captains}, want {by_side(places(case), s)}")
    c.check(f"resume: {name}", bad, f"{'top' if half == 0 else 'bottom'} {old['Inning']}, captains {captains}")


def resumes() -> dict:
    return {
        "both-top": ((*CASE["both"][:2], Settings(0, 5)), 0),
        "both-bottom": ((*CASE["both-home"][:2], Settings(1, 5, player1_is_home=True)), 1),
        "one-bottom": ((*CASE["one"][:2], Settings(5, 5)), 1),
        "cpu-top": ((*CASE["cpu"][:2], Settings(3, 5, player2_cpu_level=0)), 0),
        "cpus-bottom": ((*CASE["cpus"][:2], Settings(4, 5, player1_cpu_level=2, player2_cpu_level=1)), 1),
        "all-captains-top": ((*CASE["all-captains"][:2], Settings(2, 5)), 0),
        "all-captains-bottom": ((*CASE["all-captains"][:2], Settings(2, 5, player1_is_home=True)), 1),
        "chosen-logo-top": (({**CASE["both"][0], "Logo": 22}, {**CASE["both"][1], "Logo": 45}, Settings(0, 5)), 0),
    }


def case_next(c: Checks) -> None:
    with c.begin("next", (*CASE["cpu"][:2], Settings(0, 3, player2_cpu_level=2))) as pen:
        ready(pen)
        menus.quit_to_main_menu(pen)
        menus.wait_for_main_menu(pen)
        menus.start_exhibition(pen)
        state = qm.first_pitch(pen)
        bad = [f"team {t + 1}'s captain is {captain}, but {state['lineups'][9 * t + place][0]} is in the captain's place"
               for t, (captain, place) in enumerate(zip(state["captains"], state["captain's place"]))
               if state["lineups"][9 * t + place][0] != captain]
        c.check("next: a game from the menus has its captains", bad, f"captains {state['captains']}")


def case_refusals(c: Checks) -> None:
    good, other, _ = CASE["both"]
    players = [{**p, "Captain": int(i == 1), "CharID": LUIGI if i == 1 else p["CharID"]} for i, p in enumerate(good["Players"])]
    rosters = {
        "no logo and chemistry": {k: v for k, v in good.items() if k != "Logo and Chemistry CharID"},
        "one who can't captain": {**good, "Logo and Chemistry CharID": 20},
        "one who's on the team": {**good, "Logo and Chemistry CharID": LUIGI, "Players": [{**p, "Captain": 0} for p in players]},
        "a captain as well": {**good, "Players": players},
        "no captain, not on purpose": {k: v for k, v in good.items() if k not in ("No Captain", "Logo and Chemistry CharID")},
    }
    for name, team in rosters.items():
        try:
            with c.begin(f"refuse-{name.replace(' ', '-').replace(chr(39), '').replace(',', '')}", (team, other, Settings())):
                bad = ["it started"]
        except BullpenError as err:
            bad = [] if "refused" in str(err) or "can't be read" in str(err) else [str(err)[:300]]
        c.check(f"refusals: {name}", bad)


def case_lobby(c: Checks) -> None:
    case = (*CASE["both"][:2], Settings(4, 3))
    kw = c._options("lobby")
    args = qm.quick_args(kw["log_dir"], *case)
    with NetPlay(quick_match=Path(args[1]), **kw) as net:
        ready(net)
        states = net.both(qm.first_pitch)
        bad = qm.check(states[0], *case) + ([] if states[0] == states[1] else ["the two sides differ at the first pitch"])
        for _ in range(4):
            play.play_step(net, {"do": "take"})
        after = net.both(lambda pen: msb.read_state(pen).short())
        bad += [] if after[0] == after[1] else [f"the two sides differ after 4 pitches: {after}"]
    c.check("lobby: no captains over netplay", bad, after[0])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--binary", type=Path, help="the emulator to test (default: BULLPEN_BINARY)")
    ap.add_argument("--out", type=Path, default=Path("bullpen-captains"))
    ap.add_argument("--case", action="append", choices=("games", "stars", "resume", "next", "refusals", "lobby"), help="run only these")
    ap.add_argument("--workers", type=int, default=3)
    args = ap.parse_args(argv)
    c = Checks(args.binary, args.out)
    jobs = {f"games: {n}": lambda c, n=n, g=g: _game(c, n, g) for n, g in GAMES.items()}
    jobs |= {f"resume: {n}": lambda c, n=n, r=r: _resume(c, n, *r) for n, r in resumes().items()}
    jobs |= {"stars": case_stars, "next": case_next, "refusals": case_refusals, "lobby": case_lobby}
    jobs = {n: job for n, job in jobs.items() if not args.case or n.split(":")[0] in args.case}

    def run(job):
        name, case = job
        try:
            case(c)
        except Exception as err:    # a case that can't run is a failure, and the rest still run
            c.check(name, [f"{type(err).__name__}: {err}", traceback.format_exc()[-900:]])

    with ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(run, jobs.items()))
    failed = sum(not ok for _, ok in c.rows)
    print(f"\n{len(c.rows) - failed} of {len(c.rows)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
