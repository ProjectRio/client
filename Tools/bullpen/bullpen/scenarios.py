"""Makes the kept games (Tools/bullpen/games) from scenario definitions: run this to add a game, or
to make one again when the game code or Boot To Match changes and a plan stops making its play.

    python -m bullpen.scenarios --binary <build> make [<name> ...]   (all missing games by default)
    python -m bullpen.scenarios list

Each scenario says what situation to boot (a HUD), how to find the inputs that make its play
(searched for in throwaway emulators, as pr181 does) and what the decoded stat file must then
show. make writes the HUD and the plan into games/<name>/, then plays the game once from a fresh
boot and keeps it only if its expectations hold.

To cover something new, add a Scenario here. Name the stat file fields and values it's there
for in tracks and expect; coverage.py reports which values no game reaches yet.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import games, pr181
from .client import BullpenError


@dataclass
class Scenario:
    name: str
    about: str
    # Finds (hud path, plan) in a work folder with the given build
    find: Callable[[Path, Path], tuple[str, list[dict]]]
    expect: list[dict]
    tracks: list[str] = field(default_factory=list)
    pen: dict = field(default_factory=dict)
    made_by: dict = field(default_factory=dict)


# ---- From pr181: the PR #181 scenarios, with their searches ----

def _from_pr181(name: str, expect: list[dict], tracks: list[str]) -> Scenario:
    sc = next(s for s in pr181.SCENARIOS if s.name == name)

    def find(work: Path, binary: Path) -> tuple[str, list[dict]]:
        hud_path = str(pr181._make_hud(sc, work / "hud"))
        plan = sc.find_plan(sc, hud_path, work, binary)
        if isinstance(plan, tuple):
            hud_path, plan = plan
        return hud_path, plan

    return Scenario(name, sc.about, find, expect, tracks, pen=dict(sc.pen_args),
                    made_by={"from": f"pr181.{name}", "hud_args": pr181._hud_args(sc), "boot": sc.boot})


# ---- New scenarios: ways to find a plan ----

def _hud_sc(name: str, hud_args: dict, boot: bool = False) -> pr181.Scenario:
    """A pr181 scenario carrying just the HUD, to use pr181's HUD and search helpers. Unless the
    HUD says otherwise the CPU home team leads by 4, so the game ends with the top half."""
    return pr181.Scenario(name, "", hud_args, find_plan=None, boot=boot)


def fixed(hud_args: dict, plan: list[dict], boot: bool = False):
    """A set plan, nothing searched for."""
    def find(work: Path, binary: Path) -> tuple[str, list[dict]]:
        sc = _hud_sc("fixed", hud_args, boot)
        return str(pr181._make_hud(sc, work / "hud")), plan
    return find


def search(hud_args: dict, candidates: list[dict], want: Callable[[dict], bool], tries: int = 10,
           max_takes: int = 1, boot: bool = False):
    """Try candidates for one pitch (after up to max_takes takes) on HUDs from successive seeds
    until want(play_step's outcome) holds."""
    def find(work: Path, binary: Path) -> tuple[str, list[dict]]:
        sc = _hud_sc("search", hud_args, boot)
        return pr181._search_huds(sc, work, binary, candidates, want, tries=tries, max_takes=max_takes)
    return find


def whole_game(hud_args: dict, expect: list[dict], plan: list[dict] | None = None, tries: int = 10,
               pen: dict | None = None, boot: bool = False):
    """Play the game out from HUDs of successive seeds until its stat file meets expect: for what
    depends on the whole game (extra innings, a mercy) rather than one pitch."""
    def find(work: Path, binary: Path) -> tuple[str, list[dict]]:
        sc = _hud_sc("whole_game", hud_args, boot)
        seed = 1
        for attempt in range(tries):
            hud_path = pr181._make_hud(sc, work / f"hud-{attempt}", seed)
            seed = pr181._next_seed(sc, hud_path, seed)
            game = games.Game("try", "", plan or [], pen or {}, expect)
            game.folder = Path(hud_path).parent
            run = games.record(game, binary, work / f"try-{attempt}", "try")
            if not run.error and not games.check_expectations(game, run.writes()):
                return str(hud_path), plan or []
        raise BullpenError(f"no HUD in {tries} tries gave a game that meets {expect}")
    return find


def _swings(steal: bool = False, button: str = "A", delays=range(30, 50), sticks=True) -> list[dict]:
    """Swings at the CPU's down-the-middle pitch, whose contact window is 35-44 frames after the
    release for any pitcher, across the window and with the stick held each way."""
    out = []
    for stick in ((None, [128, 255], [128, 0], [0, 128], [255, 128]) if sticks else (None,)):
        for delay in delays:
            step = {"do": "swing", "delay": delay, "middle": True}
            if button != "A":
                step["button"] = button
            if stick:
                step["stick"] = stick
            if steal:
                step["steal"] = True
            out.append(step)
    return out


def _result(name: str) -> Callable[[dict], bool]:
    return lambda o: name in o["at_bat_results"]


def _runner_outs(o: dict) -> int:
    return sum(1 for v in o["runner_outs"].values() if v and max(v) > 0)


def _stole(o: dict) -> bool:
    """The runner on first reached second and nobody was out."""
    return 2 in o["bases_seen"].get("Runner1CurrentBase", []) and _runner_outs(o) == 0 and not o["foul"]


_RUNNER_OUT = {"Runner 1B/Out Type": {"not": "None"}}
_TWO_OUTS_EMPTY = dict(innings_selected=3, inning=3, half="top", outs=2, balls=0, strikes=0, runners="none")

SCENARIOS: list[Scenario] = [
    _from_pr181("foul_runners_on", [{"event": {"Pitch/Contact/Contact Result - Primary": "Foul"}}],
                ["foul", "runners on a foul"]),
    _from_pr181("bases_loaded_walk", [{"event": {"Result of AB": "Walk (BB)", "Runner 3B/Runner Result Base": 4}}],
                ["walk", "forced runners", "run scored"]),
    _from_pr181("caught_stealing_third_out", [{"event": _RUNNER_OUT}], ["caught stealing", "third out on a runner"]),
    _from_pr181("caught_stealing_not_third_out", [{"event": _RUNNER_OUT}], ["caught stealing"]),
    _from_pr181("pickoff_out", [{"event": _RUNNER_OUT}], ["pickoff"]),
    _from_pr181("game_ends_on_strikeout_no_replays", [{"event": {"Result of AB": "Strikeout"}}],
                ["strikeout", "replays off"]),
    _from_pr181("walk_off", [{"check": "walk_off"}], ["walk-off", "human pitching"]),
    _from_pr181("walk_off_no_replays", [{"check": "walk_off"}], ["walk-off", "replays off"]),
    _from_pr181("caught_stealing_mid_game_third_out", [{"event": _RUNNER_OUT}],
                ["caught stealing", "inning change on a runner out"]),
    _from_pr181("runner_reaches_home_on_third_out", [{"event": {"Result of AB": "Strikeout"}}],
                ["run that doesn't count"]),
    _from_pr181("fly_caught_runner_on_third", [{"event": {"Result of AB": {"in": ["Caught", "Caught line-drive"]}}}],
                ["caught fly", "run that doesn't count"]),
    _from_pr181("game_ends_on_strikeout", [{"event": {"Result of AB": "Strikeout"}}], ["strikeout", "replay"]),

    # Stats Level Up section 7's list
    Scenario("stolen_base", "a runner on first steals second safely",
             search(dict(innings_selected=3, inning=3, half="top", outs=1, runners="1"),
                    pr181._STEALS, _stole, tries=12, max_takes=1),
             [{"event": {"Runner 1B/Steal": {"not": "None"}, "Runner 1B/Out Type": "None",
                         "Runner 1B/Runner Result Base": {">=": 2}}}],
             ["steal", "Steal"]),
    Scenario("double_play", "a ground ball turned into a double play",
             search(dict(innings_selected=3, inning=3, half="top", outs=0, runners="1"),
                    _swings(), lambda o: _runner_outs(o) >= 2, tries=12, max_takes=0),
             [{"event": {"Num Outs During Play": 2}}],
             ["double play", "force out", "Num Outs During Play"]),
    Scenario("pause_mid_at_bat", "the game paused before the second pitch of an at bat, then resumed",
             fixed(dict(innings_selected=3, inning=3, half="top", outs=2, strikes=0, runners="1"),
                   [{"do": "take", "middle": True}, {"do": "take", "middle": True, "pause": True,
                                                     "pause_frames": 120}]),
             [{"event": {"Result of AB": "Strikeout"}}, {"stream": "web/ongoing_update", "writes": {">=": 2}}],
             ["pause", "event re-init", "ongoing update on a pause"]),
    # pyrio won't make a HUD the mercy rule would already have ended, so the CPU home team leads
    # by 9 and bats against the human: its next run ends the game
    Scenario("mercy", "the game ending early on the mercy rule",
             whole_game(dict(innings_selected=9, inning=4, half="bottom", outs=0, lead=9),
                        [{"check": "ended_early"}], tries=5),
             [{"check": "ended_early"}], ["mercy", "Innings Played"]),

    # Results of an at bat
    Scenario("single", "a single", search(_TWO_OUTS_EMPTY, _swings(), _result("SINGLE"), tries=6, max_takes=0),
             [{"event": {"Result of AB": "Single"}}], ["Single", "hit"]),
    Scenario("double", "a double", search(_TWO_OUTS_EMPTY, _swings(), _result("DOUBLE"), tries=10, max_takes=0),
             [{"event": {"Result of AB": "Double"}}], ["Double", "hit"]),
    Scenario("triple", "a triple", search(_TWO_OUTS_EMPTY, _swings(), _result("TRIPLE"), tries=15, max_takes=0),
             [{"event": {"Result of AB": "Triple"}}], ["Triple", "hit"]),
    Scenario("home_run", "a home run", search(_TWO_OUTS_EMPTY, _swings(), _result("HOME_RUN"), tries=15, max_takes=0),
             [{"event": {"Result of AB": "HR"}}], ["HR", "hit", "Dead Ball Reason"]),
    Scenario("strikeout_swinging", "strike three on a swing and a miss",
             search(dict(_TWO_OUTS_EMPTY, strikes=2), _swings(delays=range(0, 25, 3), sticks=False),
                    _result("STRIKEOUT"), tries=4, max_takes=0),
             [{"event": {"Result of AB": "Strikeout", "Pitch/Type of Swing": {"not": "None"}}}],
             ["Strikeout", "swing and miss"]),
    Scenario("bunt", "a bunt put in play",
             search(dict(innings_selected=3, inning=3, half="top", outs=1, runners="1"),
                    _swings(button="B", delays=range(0, 45, 3), sticks=False),
                    lambda o: bool(o["contact"]) and not o["foul"], tries=6, max_takes=0),
             [{"event": {"Pitch/Type of Swing": "Bunt"}}], ["Bunt"]),
    Scenario("sac_fly", "a fly ball caught with the runner on third tagging up and scoring",
             search(dict(innings_selected=3, inning=3, half="top", outs=1, runners="3"),
                    _swings(), lambda o: o["caught"] and not o["foul"] and o["runs"] == 1, tries=15, max_takes=0),
             [{"event": {"Result of AB": {"in": ["Caught", "Caught line-drive"]}, "RBI": 1}}],
             ["sac fly", "tag up", "RBI"]),
    Scenario("force_out", "a ground ball with a force out at second",
             search(dict(innings_selected=3, inning=3, half="top", outs=1, runners="1"),
                    _swings(), lambda o: 2 in o["runner_outs"].get("Runner1OutType", []), tries=12, max_takes=0),
             [{"event": {"Runner 1B/Out Type": "Force"}}], ["Force", "force out"]),

    # Whole games
    Scenario("extra_innings", "a tied game going to extra innings",
             whole_game(dict(innings_selected=3, inning=3, half="top", outs=2, strikes=2, lead=0),
                        [{"check": "extra_innings"}], tries=10),
             [{"check": "extra_innings"}], ["extra innings", "human pitching"]),
    Scenario("one_inning_game", "a one-inning game from its first pitch: the human bats, then pitches to the CPU",
             whole_game(dict(innings_selected=1, inning=1, half="top", outs=0, lead=0),
                        [{"event": {"Half Inning": 1, "Result of AB": {"not": "Strikeout"}}}], tries=5),
             [{"event": {"Half Inning": 1, "Result of AB": {"not": "Strikeout"}}}],
             ["first event", "CPU batting", "human pitching"]),
]


def by_name(name: str) -> Scenario:
    for sc in SCENARIOS:
        if sc.name == name:
            return sc
    raise BullpenError(f"no scenario named {name}")


def make(sc: Scenario, binary: Path, games_dir: Path = games.GAMES_DIR, work_root: Path | None = None) -> games.Game:
    """Find the scenario's plan, save it as a game, and check it from a fresh boot."""
    work = Path(tempfile.mkdtemp(prefix=f"bullpen-make-{sc.name}-", dir=work_root))
    kept = False
    try:
        hud_path, plan = sc.find(work, Path(binary))
        game = games.Game(sc.name, sc.about, plan, sc.pen, sc.expect, sc.tracks, sc.made_by)
        game.save(work)  # work/<name>, laid out as in games/
        shutil.copyfile(hud_path, game.folder / "hud.json")
        run = games.record(game, Path(binary), work / "check", "check")
        if run.error:
            raise BullpenError(f"the game didn't play from a fresh boot: {run.error}")
        failures = games.check_expectations(game, run.writes())
        if failures:
            kept = True  # left for a look at what the game did record
            raise BullpenError("the game doesn't make its play from a fresh boot: " + "; ".join(failures)
                               + f" (its run is kept in {work / 'check'})")
        dest = Path(games_dir) / sc.name
        shutil.rmtree(dest, ignore_errors=True)
        shutil.copytree(game.folder, dest)
        return games.load(dest)
    finally:
        if not kept:
            shutil.rmtree(work, ignore_errors=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--binary", type=Path, help="the build to search and check with")
    ap.add_argument("--games", type=Path, default=games.GAMES_DIR)
    ap.add_argument("--again", action="store_true", help="make games that already exist again")
    ap.add_argument("command", choices=["make", "list"])
    ap.add_argument("names", nargs="*")
    a = ap.parse_args(argv)
    if a.command == "list":
        have = {f.name for f in a.games.iterdir()} if a.games.exists() else set()
        for sc in SCENARIOS:
            print(f"{'kept ' if sc.name in have else 'MISSING'} {sc.name}: {sc.about}")
        return 0
    if not a.binary:
        ap.error("make needs --binary")
    todo = [by_name(n) for n in a.names] if a.names else \
        [sc for sc in SCENARIOS if a.again or not (a.games / sc.name / "game.json").exists()]
    failed = []
    for sc in todo:
        print(f"=== {sc.name}: {sc.about}", flush=True)
        try:
            game = make(sc, a.binary, a.games)
            print(f"kept, plan {game.plan}", flush=True)
        except BullpenError as e:
            print(f"couldn't make it: {str(e).splitlines()[0]}", flush=True)
            failed.append(sc.name)
    if failed:
        print(f"\nnot made: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
