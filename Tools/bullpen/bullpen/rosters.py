"""The kept games that put every character at bat, on base, on the mound and in the field, and show
every team logo and stadium: roster_01 to roster_27, three short plays each.

    python -m bullpen.rosters [--binary <build>] [--only 3]     # makes them again

In each, the top of the last inning has two on and two out: the batter grounds back to the pitcher
for the third out. In the bottom of a tied inning the first batter grounds back to the other
pitcher, and the second hits the walk-off home run.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import answer_key, games, hud
from .client import BullpenError, _default_binary
from .fork import default_workers

GAMES = 27
LOGOS = 48
COMEBACKER = {"do": "at_bat", "pitch": "change-up", "swing": {"aim": 100, "hit": [0x400, -30, 110]},
              "field": {"throw_to": "FIRST"}}
HOME_RUN = {"do": "at_bat", "pitch": "change-up", "swing": {"aim": 100, "hit": [0x400, 400, 250]},
            "field": {"inputs": []}}


def lineups(n: int) -> tuple[list, list, tuple[int, int]]:
    """Away and home batting orders for game n (0-26) and each captain's slot: away 1 and 2 are on
    base and 3 bats, home 0 and 1 bat, and slot 8 pitches."""
    from pyrio import Character
    everyone = sorted(Character, key=int)

    def pick(offset: int):
        return everyone[(2 * n + offset) % len(everyone)]
    away: list = [None] * 9
    home: list = [None] * 9
    home[8], away[8] = pick(0), pick(1)
    away[3], home[0] = pick(12), pick(13)
    away[2], away[1] = pick(24), pick(25)
    used = {c for c in away + home if c is not None}
    rest = [c for c in everyone if c not in used]
    captains = []
    for team in (away, home):
        slot = next((i for i, c in enumerate(team) if c is not None and c.is_captain), None)
        if slot is None:
            slot = 4
            team[slot] = next(c for c in rest if c.is_captain)
            rest.remove(team[slot])
        captains.append(slot)
    for team in (away, home):
        for i, c in enumerate(team):
            if c is None:
                team[i] = rest.pop(0)
    return away, home, (captains[0], captains[1])


def make(n: int, binary: Path, games_dir: Path) -> games.Game:
    away, home, captains = lineups(n)
    logos = (2 * n % LOGOS, (2 * n + 1) % LOGOS)
    name = f"roster_{n + 1:02}"
    plan = [COMEBACKER, COMEBACKER, HOME_RUN]
    expect = [{"event": {"Half Inning": 0, "Result of AB": "Out", "Pitch/Pitcher Char Id": home[8].label,
                         "Pitch/Contact/First Fielder/Fielder Character": home[8].label,
                         "Runner Batter/Runner Char Id": away[3].label,
                         "Runner 1B/Runner Char Id": away[2].label, "Runner 2B/Runner Char Id": away[1].label}},
              {"event": {"Half Inning": 1, "Result of AB": "Out", "Pitch/Pitcher Char Id": away[8].label,
                         "Pitch/Contact/First Fielder/Fielder Character": away[8].label,
                         "Runner Batter/Runner Char Id": home[0].label}},
              {"check": "walk_off"}]
    with tempfile.TemporaryDirectory(prefix=f"bullpen-{name}-") as tmp:
        path = hud.boot_hud(Path(tmp) / "hud", innings_selected=1, inning=1, half="top", outs=2, runners="1,2",
                            batter=3, roster_away=[c.label for c in away], roster_home=[c.label for c in home],
                            captains=captains, stadium=n % 6, logos=logos, home_player="Bullpen 2")
        game = games.Game(name, f"every character, logo and stadium, part {n + 1} of {GAMES}", plan,
                          {"no_replays": True}, expect, ["roster"], {"rosters.py": n})
        game.save(Path(tmp))
        (game.folder / "hud.json").write_bytes(path.read_bytes())
        run = games.record(game, binary, Path(tmp) / "run", "check")
        if run.error:
            raise BullpenError(f"{name}: {run.error}")
        wrong = games.check_expectations(game, run.writes(), run.log())
        wrong += [str(p) for p in answer_key.check_run(Path(tmp) / "run" / "check")]
        if wrong:
            raise BullpenError(f"{name}: " + "; ".join(wrong))
        game.save(games_dir)
        (Path(games_dir) / name / "hud.json").write_bytes(path.read_bytes())
    return game


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--binary", type=Path)
    ap.add_argument("--only", type=int, action="append", help="just this one, 1 to 27")
    ap.add_argument("--games", type=Path, default=games.GAMES_DIR)
    ap.add_argument("--jobs", type=int, default=default_workers())
    a = ap.parse_args(argv)
    binary = a.binary or _default_binary()
    failed = 0

    def one(n: int) -> str:
        try:
            make(n, binary, a.games)
            return ""
        except BullpenError as err:
            return str(err)
    todo = [n - 1 for n in a.only] if a.only else list(range(GAMES))
    with ThreadPoolExecutor(a.jobs) as pool:
        for n, err in zip(todo, pool.map(one, todo)):
            failed += bool(err)
            print(f"roster_{n + 1:02}: {err or 'made'}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
