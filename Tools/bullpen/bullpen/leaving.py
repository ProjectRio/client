"""Makes the kept games that aren't one emulator playing from a HUD to the end: quits from each side,
console resets, a crash, a second game after a quit, a game from the menus, modes that aren't recorded,
and netplay.

    python -m bullpen.leaving [--only quit] [--games <folder>]

Each game is kept once a run of it meets its expectations.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import games, hud
from .client import _default_binary

SITUATION = dict(innings_selected=3, inning=2, half="top", outs=1, runners="1", lead=1, home_player="Bullpen 2")
SINGLE = {"do": "at_bat", "pitch": "change-up", "swing": {"aim": 100, "hit": [0x400, 200, 150]},
          "field": {"throw_to": "SECOND"}}
QUIT_FILES = {"stream": "stat/quit.decode.<time>_Bullpen-Vs-Bullpen 2_<GameID>.json", "writes": 1}


def quitter(who: str) -> dict:
    return {"game": {"Quitter Team": who}}


def target(name: str) -> dict:
    return {"target": name}


# name: (about, situation or None for the main menu, plan, emulator options, expectations)
GAMES: dict[str, tuple[str, dict | None, list[dict], dict, list[dict]]] = {
    "quit_away_batting": ("The away team quits from the pause menu while batting", SITUATION,
                          [SINGLE, {"do": "quit", "port": 0}], {}, [quitter("Away"), QUIT_FILES]),
    "quit_home_fielding": ("The home team quits while fielding, before the first pitch", SITUATION,
                           [{"do": "quit", "port": 1}], {}, [quitter("Home"), QUIT_FILES]),
    "quit_home_batting": ("The home team quits while batting", dict(SITUATION, half="bottom"),
                          [SINGLE, {"do": "quit", "port": 1}], {}, [quitter("Home"), QUIT_FILES]),
    "quit_away_fielding": ("The away team quits while fielding, mid at bat", dict(SITUATION, half="bottom"),
                           [{"do": "at_bat", "pitch": "curve"}, {"do": "quit", "port": 0}], {},
                           [quitter("Away"), QUIT_FILES]),
    "quit_then_new_game": ("A quit, then a fresh game from the menus: the second isn't marked as loaded from a HUD",
                           SITUATION, [SINGLE, {"do": "quit"}, {"do": "menu_game"}, {"do": "quit"}], {},
                           [target("path.game.hud_flag_cleared"), {"game": {"Loaded from HUD": 0}}]),
    "reset_before_pitch": ("The console is reset before a pitch: the game is gone, so nobody quit", SITUATION,
                           [SINGLE, {"do": "reset"}], {}, [quitter("None"), QUIT_FILES]),
    "reset_in_replay": ("The console is reset during a home run's replay: the play is kept", SITUATION,
                        [{"do": "reset", "when": "replay"}], {"no_replays": False},
                        [quitter("None"), {"event": {"Result of AB": "HR"}}]),
    "crash_mid_game": ("The emulator closes with the game unfinished", SITUATION,
                       [SINGLE, {"do": "stop"}], {}, [quitter("Crash"), {"event": {"Result of AB": {"not": "None"}}}]),
    "menu_game_quit": ("A game started from the main menu, against the CPU", None,
                       [{"do": "menu_game"}, {"do": "take"}, {"do": "take"}, {"do": "quit"}], {},
                       [target("path.game.booted_normally"), quitter("Home")]),
    "netplay_game": ("Two clients play over netplay and write the same stat file", dict(SITUATION, inning=3),
                     [SINGLE, {"do": "at_bat", "pitch": "curve", "steal": True}], {"netplay": True},
                     [{"game": {"Netplay": 1, "Away Player": "Bullpen", "Home Player": "Bullpen 2"}}]),
    "netplay_quit": ("The guest quits a netplay game", SITUATION, [SINGLE, {"do": "quit", "port": 1}],
                     {"netplay": True}, [quitter("Home"), {"game": {"Netplay": 1}}, QUIT_FILES]),
    "netplay_desync": ("The two sides differ: no HUD is written once the client notices", dict(SITUATION, inning=3),
                       [{"do": "at_bat", "pitch": "curve"}, {"do": "desync"}, SINGLE], {"netplay": True},
                       [target("path.hud.desync_skip"), {"game": {"Netplay": 1}}]),
    **{f"mode_{mode.replace(' ', '_')}": (f"{mode.capitalize()} isn't recorded: nothing is written", None,
                                         [{"do": "mode", "mode": mode}], {},
                                         [{"stream": s, "writes": 0} for s in ("hud/decoded.hud.json", "web/populate_db")])
       for mode in ("practice", "minigames", "toy field")},
}


def make(name: str, folder: Path, binary: Path) -> list[str]:
    about, situation, plan, pen, expect = GAMES[name]
    game = games.Game(name, about, plan, {"no_replays": True, **pen}, expect, ["game-flow"],
                      {"by": "leaving.py", **({"situation": situation} if situation else {})})
    with tempfile.TemporaryDirectory(prefix=f"bullpen-{name}-") as tmp:
        boot = hud.boot_hud(Path(tmp) / "hud", **situation).read_bytes() if situation else None

        def save(where: Path) -> None:
            game.save(where)
            if boot:
                (Path(where) / name / "hud.json").write_bytes(boot)
        save(Path(tmp) / "games")
        run = games.record(game, binary, Path(tmp) / "run", "check")
        problems = [run.error] if run.error else games.check_expectations(game, run.writes(), run.log())
        if not problems:
            save(folder)
    return problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", action="append", default=[])
    ap.add_argument("--games", type=Path, default=games.GAMES_DIR)
    ap.add_argument("--jobs", type=int, default=4)
    a = ap.parse_args(argv)
    names = [n for n in GAMES if not a.only or any(o in n for o in a.only)]
    binary, failed = _default_binary(), 0
    with ThreadPoolExecutor(a.jobs) as pool:
        for name, problems in zip(names, pool.map(lambda n: make(n, a.games, binary), names)):
            print(f"{'kept' if not problems else 'NOT KEPT'}  {name}" + "".join(f"\n    {p}" for p in problems), flush=True)
            failed += bool(problems)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
