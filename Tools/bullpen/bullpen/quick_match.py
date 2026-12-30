"""Checks the client's Quick Match: does it start the match the menus would have?

    python -m bullpen.quick_match --binary Binary/x64/DolphinNoGUI.exe --out qm

Each case is two rosters and the Quick Match window's settings. It's started twice, once by Quick Match
(--bullpen-quick-match, the code the window's Start button runs) and once by drafting the same teams on
the game's own screens (draft.py), and everything the game holds about the match at the first pitch is
compared. --draft-binary drafts on another build, such as the release, which has no Quick Match.

Each start is also checked against the rosters themselves. That alone covers what the menus can't
do: a character picked twice, a chosen logo, and a different level for each CPU.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

from . import boot_check, draft, menus, msb
from .client import Bullpen
from .draft import Settings

STADIUM_IDS = (0, 4, 2, 3, 5, 1)        # cursorToStadIDMapping: the game's IDs in the stadium screen's order
GAME_INIT, INNING_SETTINGS = 0x800E86FC, 0x800E8754
CPU_LEVEL = msb.G_GAMELOGIC + 0x14      # AIDifficulty0Special3Weak, u32[2]: away, home
TABLES = draft.TABLES
CAPTAINS = draft.CAPTAIN_IDS

# Every stadium, number of innings, controller and switch, in as few matches as show each at least once
SETTINGS = {
    "mario-9": Settings(0, 9),
    "peach-1-home": Settings(1, 1, star_skills=False, mercy=False, player1_is_home=True),
    "wario-3-cpu": Settings(2, 3, mercy=False, player2_cpu_level=3),
    "yoshi-5-cpu-home": Settings(3, 5, star_skills=False, player1_is_home=True, player2_cpu_level=0),
    "dk-7-port3": Settings(4, 7, player2_port=3),
    "bowser-9-port4-home": Settings(5, 9, mercy=False, player1_is_home=True, player2_port=4),
    "mario-1-cpu-home": Settings(0, 1, player1_is_home=True, player2_cpu_level=1),
    "peach-5-cpu": Settings(1, 5, player2_cpu_level=2),
    "wario-3-cpus": Settings(2, 3, player1_cpu_level=1, player2_cpu_level=1),
    "dk-9-cpus-home": Settings(4, 9, star_skills=False, player1_is_home=True, player1_cpu_level=0, player2_cpu_level=0),
}


def roster(chars: list[int], captain: int | None, *, positions: list[int] | None = None, name: str = "Team",
           hands: dict[int, tuple[int, int]] | None = None, superstars: tuple[int, ...] = (),
           logo: int | None = None, logo_and_chemistry: int | None = None) -> dict:
    """A saved roster. captain is a place in the batting order, or None for a team with no captain, which
    needs a character for its logo_and_chemistry; hands (batting, fielding; 1 is left) and
    superstars go by place too."""
    out = {"Roster Format": 1, "ID": name.lower().replace(" ", "-"), "Name": name, "Players": [
        {"CharID": c, "Fielding Position": (positions or range(9))[i], "Batting Hand": (hands or {}).get(i, (0, 0))[0],
         "Fielding Hand": (hands or {}).get(i, (0, 0))[1], "Superstar": int(i in superstars),
         "Captain": int(i == captain)} for i, c in enumerate(chars)]}
    if logo is not None:
        out["Logo"] = logo
    if captain is None:
        out["No Captain"] = 1
        if logo_and_chemistry is not None:
            out["Logo and Chemistry CharID"] = logo_and_chemistry
    return out


def first_pitch(pen: Bullpen) -> dict:
    """What the game holds about the match, once the first pitcher is ready."""
    r = pen.read
    gl = msb.G_GAMELOGIC
    raw = pen.read_bytes(draft.ROSTER, 18 * draft.ROSTER_SIZE)
    state = {
        "batting team": r(msb.A.BattingTeam, 4),
        "inning": (r(msb.A.Inning), r(msb.A.HalfInning)), "score": (r(msb.A.AwayScore, 2), r(msb.A.HomeScore, 2)),
        "count": (r(msb.A.Balls), r(msb.A.Strikes), r(msb.A.Outs)),
        "innings selected": r(msb.A.InningsSelected),
        "stadium id": r(GAME_INIT + 9), "home/away setting": r(GAME_INIT + 0xE), "players": r(GAME_INIT + 0x10),
        "controllers": (r(msb.A.Player1Port), r(msb.A.Player2Port)),
        "star skills": r(INNING_SETTINGS + 4), "mercy runs": r(INNING_SETTINGS + 5),
        "control options": pen.read_bytes(INNING_SETTINGS + 7, 28).hex(" ", 1),
        "team is CPU": r(msb.A.TeamIsCPU, count=2), "CPU levels": cpu_levels(pen), "recorded CPU levels": recorded_cpu_levels(pen),
        "captains": r(TABLES + 0x46E0, 4, count=2),
        "captain's place": r(TABLES + 0x4709, count=2), "captain's slot": r(TABLES + 0x470B, count=2),
        "team names": r(TABLES + 0x470D, count=2), "starting stars": r(TABLES + 0x470F, count=2),
        "logos": [r(a, 4) for a in boot_check.LOGOS],
        "superstars": r(draft.STARRED, count=18), "good chemistry": r(TABLES + 0x47F9, type="s8", count=162),
        "lineups": [(raw[i * 0xA0 + 0x25], raw[i * 0xA0 + 0x27], raw[i * 0xA0 + 0x26]) for i in range(18)],
        "positions": [r(draft.LINEUP + 4 * i + 2) for i in range(18)],
        "lineup records": pen.read_bytes(draft.LINEUP, 72).hex(" ", 4),
        "game logic": pen.read_bytes(gl, 0x158).hex(" ", 4),
    }
    state["field"] = boot_check.read_field(pen)
    state["characters' stats"] = [raw[i * 0xA0:(i + 1) * 0xA0].hex() for i in range(18)]
    return state


def cpu_levels(pen: Bullpen) -> dict:
    """The CPU's levels, and everything the game works out from them. By side: away, home."""
    r = pen.read
    return {"levels": r(CPU_LEVEL, 4, count=2), "scaled": r(msb.G_AILOGIC + 0x46, count=2),
            "multipliers": [round(x, 3) for x in r(msb.G_AILOGIC, 4, type="f32", count=2)],
            "pitcher": r(msb.G_PITCHER + 0x140), "batter": r(msb.G_BATTER + 0x79)}


def recorded_cpu_levels(pen: Bullpen) -> list | None:
    """The stat file's, away then home, or None from a build that doesn't record them."""
    stat = pen.stats(decoded=False)
    return [stat[f"{side} CPU Level"] for side in ("Away", "Home")] if "Away CPU Level" in stat else None


def check_cpu_levels(state: dict, by_side: list[int | None], batting: int, pitcher_and_batter: bool = True) -> list[str]:
    """What's wrong with cpu_levels(), given the level each side (away, home) should have, or None for a
    person's. A person's team has a level of its own, which means nothing."""
    bad = []
    for side, level in enumerate(by_side):
        name = ("away", "home")[side]
        if level is None:
            continue
        for key, want in (("levels", level), ("scaled", level * 255 // 4), ("multipliers", round((level * 255 // 4) / 255, 3))):
            if state[key][side] != want:
                bad.append(f"the {name} CPU's {key} is {state[key][side]}, want {want}")
        who = "batter" if side == batting else "pitcher"
        if pitcher_and_batter and state[who] != level:
            bad.append(f"the {name} CPU's {who} plays at level {state[who]}, want {level}")
    return bad


def check(state: dict, player1: dict, player2: dict, s: Settings) -> list[str]:
    """What's wrong with a first pitch, going by the rosters and settings."""
    teams = (player1["Players"], player2["Players"])
    away = 1 if s.player1_is_home else 0
    want = {
        "batting team": away, "inning": (1, 0), "score": (0, 0), "count": (0, 0, 0), "innings selected": s.innings,
        "stadium id": STADIUM_IDS[s.stadium], "star skills": int(s.star_skills), "mercy runs": 10 if s.mercy else 0,
        "team is CPU": [int(level is not None) for level in s.cpu_levels],
        "captains": [draft.captain_screen_pick(r) for r in (player1, player2)],
        "superstars": [p["Superstar"] for t in teams for p in t],
        "lineups": [(p["CharID"], p["Batting Hand"], p["Fielding Hand"]) for t in teams for p in t],
        "positions": [p["Fielding Position"] for t in teams for p in t],
    }
    state = _json(state)
    bad = [f"{k} is {state[k]}, want {v}" for k, v in _json(want).items() if state[k] != v]
    by_side = list(s.cpu_levels[::-1] if s.player1_is_home else s.cpu_levels)
    bad += check_cpu_levels(state["CPU levels"], by_side, 0)
    if state["recorded CPU levels"] not in (None, by_side):
        bad.append(f"the stat file's CPU levels are {state['recorded CPU levels']}, want {by_side}")
    places = state["captain's place"]
    for t, players in enumerate(teams):
        place = draft.captain_place(players)
        if places[t] != place:
            bad.append(f"team {t + 1}'s captain is in place {places[t]}, want {place}")
    who = (state["field"]["cpu_bats"], state["field"]["cpu_pitches"])
    if who != (int(by_side[0] is not None), int(by_side[1] is not None)):
        bad.append(f"whether the CPU bats and pitches is {who}")
    port = state["controllers"][1]
    if not s.against_cpu and port != s.player2_port - 1:
        bad.append(f"player 2 is on controller {port + 1}, want {s.player2_port}")
    batting, fielding = teams[away], teams[away ^ 1]
    by_position = [next(p["CharID"] for p in fielding if p["Fielding Position"] == i) for i in range(9)]
    if state["field"]["batter"] != batting[0]["CharID"]:
        bad.append(f"{state['field']['batter']} bats first, want {batting[0]['CharID']}")
    for what in ("fielders", "models"):
        if state["field"][what] != by_position:
            bad.append(f"the {what} are {state['field'][what]}, want {by_position}")
    for row, team in ((0, away), (1, away ^ 1)):
        logo = (player1, player2)[team].get("Logo")
        if logo is not None and state["logos"][row] != logo:
            bad.append(f"team {team + 1}'s logo is {state['logos'][row]}, want {logo}")
    return bad


def differences(menus_state: dict, quick: dict) -> list[str]:
    out = []
    for key, a in menus_state.items():
        b = quick[key]
        if a == b or (key == "recorded CPU levels" and None in (a, b)):
            continue
        if key == "characters' stats":
            for i, (x, y) in enumerate(zip(a, b)):
                if x != y:
                    x, y = bytes.fromhex(x), bytes.fromhex(y)
                    out.append(f"team {i // 9 + 1} batter {i % 9 + 1}'s stats: " + ", ".join(
                        f"+{j:#x} menus {x[j]:#x} quick {y[j]:#x}" for j in range(len(x)) if x[j] != y[j]))
        elif isinstance(a, str) and " " in a:
            x, y = bytes.fromhex(a), bytes.fromhex(b)
            out.append(f"{key}: " + ", ".join(f"+{j:#x} menus {x[j]:#x} quick {y[j]:#x}" for j in range(len(x)) if x[j] != y[j]))
        elif key == "good chemistry":
            # Reordering the batters in the menus leaves gaps in these lists; who's in them is what counts
            out += [f"team {i // 9 + 1} batter {i % 9 + 1}'s good chemistry: menus {x}, quick {y}" for i in range(18)
                    if (x := sorted(a[9 * i:9 * i + 9])) != (y := sorted(b[9 * i:9 * i + 9]))]
        else:
            out.append(f"{key}: menus {a}, quick {b}")
    return out


def by_draft(pen: Bullpen, player1: dict, player2: dict, s: Settings) -> dict:
    menus.wait_for_main_menu(pen)
    draft.start_match(pen, player1, player2, s)
    return first_pitch(pen)


def quick_args(folder: Path, player1: dict, player2: dict, s: Settings) -> list[str]:
    """The options that start this match by Quick Match. The files go in folder."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "quick_match.json"
    path.write_text(json.dumps({"player1": player1, "player2": player2, **asdict(s)}, indent=1))
    return ["--bullpen-quick-match", str(path.resolve())]


def by_quick_match(pen: Bullpen) -> dict:
    """The pen was started with quick_args()."""
    msb.wait_for_game_start(pen, 9000)
    msb.wait_for_pitch_ready(pen)
    return first_pitch(pen)


def drafted_teams(seed: int, first_captain: int, second_captain: int) -> tuple[dict, dict]:
    """Two teams the menus could draft: no character twice, not even in another colour, with the captains
    anywhere in the order and everything else about each player at random."""
    rnd = random.Random(seed)
    groups = [list(g) for g in COLOURS]
    coloured = {c for g in groups for c in g}
    groups += [[c] for c in range(54) if c not in coloured and c not in (first_captain, second_captain)]
    rnd.shuffle(groups)
    picks = [rnd.choice(g) for g in groups[:16]]
    out = []
    for name, captain, others in (("One", first_captain, picks[:8]), ("Two", second_captain, picks[8:])):
        place = rnd.randrange(9)
        chars = others[:place] + [captain] + others[place:]
        positions = rnd.sample(range(9), 9)
        out.append(roster(chars, place, name=name, positions=positions,
                          hands={i: (rnd.randrange(2), rnd.randrange(2)) for i in range(9)},
                          superstars=tuple(i for i in range(9) if rnd.random() < 0.4)))
    return out[0], out[1]


# variantPairs: the characters that come in colours
COLOURS = ((12, 42), (13, 29, 30, 31, 32), (20, 43), (16, 44, 45, 46, 47), (21, 22, 23), (24, 25, 26), (33, 34, 35, 36),
           (48, 49, 50, 51), (27, 52, 53))


def cases() -> dict[str, tuple[dict, dict, Settings]]:
    out = {}
    for i, (name, settings) in enumerate(SETTINGS.items()):
        out[name] = (*drafted_teams(100 + i, CAPTAINS[2 * i % 12], CAPTAINS[(2 * i + 1 + i // 6 * 2) % 12]), settings)
    return out | no_captain_cases()


def no_captain_cases() -> dict[str, tuple[dict, dict, Settings]]:
    """Teams with no captain, against each other, a team with one, and the CPU. Some have captains playing as
    ordinary players, and one's logo and chemistry are from a character on the other team."""
    def team(seed: int, chars: list[int], logo_and_chemistry: int) -> dict:
        rnd = random.Random(seed)
        return roster(chars, None, name=f"Nobody {seed}", positions=rnd.sample(range(9), 9),
                      hands={i: (rnd.randrange(2), rnd.randrange(2)) for i in range(9)},
                      superstars=tuple(i for i in range(9) if rnd.random() < 0.4), logo_and_chemistry=logo_and_chemistry)
    captained = roster([17, 6, 15, 39, 40, 41, 20, 27, 12], 1, name="Captained", positions=[3, 1, 0, 2, 8, 7, 6, 5, 4])
    return {
        "no-captain-both": (team(1, [7, 8, 14, 15, 18, 28, 37, 38, 39], 0), team(2, [40, 41, 12, 13, 16, 20, 21, 24, 27], 9),
                            Settings(0, 9)),
        "no-captain-both-home": (team(3, [1, 17, 7, 33, 14, 18, 28, 48, 41], 5), team(4, [6, 8, 15, 37, 38, 39, 40, 13, 21], 2),
                                 Settings(1, 5, player1_is_home=True)),
        "no-captain-one": (team(5, [7, 4, 8, 14, 18, 28, 37, 38, 24], 11), captained, Settings(5, 3)),
        "no-captain-other": (captained, team(6, [2, 0, 9, 7, 8, 14, 18, 28, 37], 19), Settings(3, 9, player1_is_home=True)),
        "no-captain-cpu": (team(7, [10, 7, 8, 14, 15, 18, 28, 37, 38], 3), team(8, [41, 40, 39, 13, 16, 20, 3, 21, 24], 10),
                           Settings(3, 3, player2_cpu_level=0)),
        "no-captain-cpu-home": (team(9, [11, 7, 8, 14, 15, 18, 28, 37, 38], 4), team(10, [5, 1, 41, 40, 39, 13, 16, 20, 25], 6),
                                Settings(2, 7, player1_is_home=True, player2_cpu_level=3)),
        "no-captain-cpus": (team(11, [35, 7, 8, 14, 15, 18, 28, 37, 38], 17), team(12, [41, 40, 39, 42, 30, 43, 45, 22, 52], 1),
                            Settings(4, 1, player1_cpu_level=1, player2_cpu_level=1)),
        "no-captain-all-captains": (team(13, [1, 2, 3, 4, 5, 6, 9, 10, 11], 0), team(14, [7, 8, 14, 15, 18, 28, 37, 38, 39], 17),
                                    Settings(0, 3)),
    }


def quick_only_cases() -> dict[str, tuple[dict, dict, Settings]]:
    """What the menus can't draft: the same characters again, logos the player chose, and two CPU levels."""
    one = roster([0] * 9, 0, name="All Mario", hands={i: (i % 2, i // 2 % 2) for i in range(9)},
                 superstars=(0, 2, 4), logo=0)
    two = roster([0, 0, 5, 5, 8, 21, 8, 21, 5], 0, name="Doubles", positions=[8, 7, 6, 5, 4, 3, 2, 1, 0], logo=30)
    logos = drafted_teams(7, 3, 9)
    nobody = roster([8] * 9, None, name="All one", logo_and_chemistry=5)
    return {"duplicates": (one, two, Settings(0, 9)),
            "duplicates-cpu-home": (two, one, Settings(4, 5, player1_is_home=True, player2_cpu_level=2)),
            "cpus-weak-special": (*drafted_teams(8, 0, 9), Settings(0, 3, player1_cpu_level=3, player2_cpu_level=0)),
            "cpus-weak-special-home": (*drafted_teams(9, 4, 11), Settings(3, 1, player1_is_home=True, player1_cpu_level=3,
                                                                          player2_cpu_level=0)),
            "cpus-strong-normal": (*drafted_teams(10, 6, 2), Settings(5, 7, mercy=False, player1_cpu_level=1, player2_cpu_level=2)),
            "no-captain-duplicates-logo": (nobody, {**two, "Logo": 12}, Settings(1, 9)),
            "logo-and-auto": ({**logos[0], "Logo": 40}, logos[1], Settings(1, 3))}


def _start(how: str, folder: Path, binary: Path | None, case) -> dict:
    """One start of a case, kept in <how>.json so that a later run can use it again."""
    kept = folder / f"{how}.json"
    if kept.exists():
        return json.loads(kept.read_text())
    one, two, s = case
    kw = dict(log_dir=folder / how, controllers=max(2, s.player2_port), reply_timeout=120)
    if binary:
        kw["binary"] = Path(binary)
    if how == "quick":
        kw["extra_args"] = quick_args(folder, one, two, s)
    with Bullpen(**kw) as pen:
        state = by_quick_match(pen) if how == "quick" else by_draft(pen, one, two, s)
    kept.write_text(json.dumps(state, indent=1))
    return json.loads(kept.read_text())


def _json(value):
    return json.loads(json.dumps(value))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--binary", type=Path, help="the emulator with Quick Match (default: BULLPEN_BINARY)")
    ap.add_argument("--draft-binary", type=Path, help="the emulator to draft on (default: the same)")
    ap.add_argument("--out", type=Path, default=Path("bullpen-quick-match"))
    ap.add_argument("--case", action="append", help="run just this case (repeatable)")
    ap.add_argument("--only", choices=("menus", "quick"), help="just one way of starting")
    ap.add_argument("--workers", type=int, default=3)
    args = ap.parse_args(argv)
    both, quick_only = cases(), quick_only_cases()
    names = args.case or [*both, *quick_only]
    jobs = [(name, how) for how in ("menus", "quick") for name in names
            if args.only in (None, how) and (how == "quick" or name in both)]

    def run(job):
        name, how = job
        folder = args.out / name
        folder.mkdir(parents=True, exist_ok=True)
        binary = args.binary if how == "quick" else args.draft_binary or args.binary
        try:
            return _start(how, folder, binary, {**both, **quick_only}[name])
        except Exception as err:
            return f"{type(err).__name__}: {str(err)[:1500]}\n{traceback.format_exc()[-600:]}"

    with ThreadPoolExecutor(args.workers) as pool:
        states = dict(zip(jobs, pool.map(run, jobs)))
    failed = 0
    for name in names:
        case = {**both, **quick_only}[name]
        for how in ("menus", "quick"):
            state = states.get((name, how))
            if state is None:
                continue
            bad = [state] if isinstance(state, str) else check(state, *case)
            failed += bool(bad)
            print("FAIL" if bad else "PASS", name, how, "against the rosters")
            print("".join(f"      {b}\n" for b in bad), end="")
        pair = [states.get((name, how)) for how in ("menus", "quick")]
        if all(isinstance(p, dict) for p in pair):
            diffs = differences(*pair)
            print("SAME" if not diffs else "DIFF", name, "menus against Quick Match")
            print("".join(f"      {d}\n" for d in diffs), end="")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
