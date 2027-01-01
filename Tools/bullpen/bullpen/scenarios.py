"""Makes the kept games (Tools/bullpen/games) from scenario definitions: run this to add a game, or
to make one again when the game code or Boot To Match changes and a plan stops making its play.

    python -m bullpen.scenarios --binary <build> make [<name> ...]   (all missing games by default)
    python -m bullpen.scenarios list

Each scenario says what situation to boot (a HUD), how to find the inputs that make its play
(searched for in throwaway emulators, as pr181 does) and what the decoded stat file must then
show. make writes the HUD and the plan into games/<name>/, then plays the game once from a fresh
boot and keeps it only if its expectations hold.

To cover something new, add a Scenario here, with its categories and what the stat file must show
in expect. coverage.py reports which of the testing inventory's targets no game reaches yet.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import games, hud, pr181
from .client import BullpenError


CODES_DIR = Path(__file__).resolve().parents[1] / "codes"


@dataclass
class Scenario:
    name: str
    about: str
    # Finds (hud path, plan) in a work folder with the given build
    find: Callable[[Path, Path], tuple[str, list[dict]]]
    expect: list[dict]
    # what kind of game it is (at-bat, baserunning, fielding, game-flow, pause, hud, web), as in
    # games.py; compare --category picks games by these
    categories: list[str] = field(default_factory=list)
    pen: dict = field(default_factory=dict)
    made_by: dict = field(default_factory=dict)
    known: list[dict] = field(default_factory=list)     # see games.known_problems
    codes: str | None = None                            # a file in codes/ to play with


# ---- From pr181: the PR #181 scenarios, with their searches ----

def _from_pr181(name: str, expect: list[dict], categories: list[str]) -> Scenario:
    sc = next(s for s in pr181.SCENARIOS if s.name == name)

    def find(work: Path, binary: Path) -> tuple[str, list[dict]]:
        hud_path = str(pr181._make_hud(sc, work / "hud"))
        plan = sc.find_plan(sc, hud_path, work, binary)
        if isinstance(plan, tuple):
            hud_path, plan = plan
        return hud_path, plan

    return Scenario(name, sc.about, find, expect, categories, pen=dict(sc.pen_args),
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


def both(situation: dict, plan: list[dict]):
    """A set plan with both teams played by controllers, so nothing hangs on what a CPU does or on the
    game's luck: hits are placed (see batting.swing's hit), and the fielders throw where the plan says.
    home_player="CPU" gives that team back to the CPU."""
    def find(work: Path, binary: Path) -> tuple[str, list[dict]]:
        return str(hud.boot_hud(work / "hud", **{"home_player": "Bullpen 2", **situation})), plan
    return find


def _placed(horizontal: int, vertical: int, power: int, **step) -> dict:
    """A pitch hit to a set place: 0x200 is down the first base line, 0x400 to center, 0x600 to third."""
    return {"do": "at_bat", "pitch": "curve", "swing": {"aim": 100, "hit": [horizontal, vertical, power]}, **step}


def _offer(inputs: list, **step) -> dict:
    """A pitch with the batter's inputs from the windup on."""
    return {"do": "at_bat", "pitch": "curve", "batter": inputs, **step}


_SLAP_EARLY = [[30, ["A"]], [32, []]]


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
            if not run.error and not games.check_expectations(game, run.writes(), run.log()):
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
_ONE_OUT_EMPTY = dict(innings_selected=3, inning=3, half="top", outs=1, runners="none", lead=6)
_GROUNDER = _placed(0x400, 30, 60, field={"throw_to": "FIRST"})     # to the pitcher
_WALK_OFF = dict(innings_selected=3, inning=3, half="bottom", outs=1, runners="3", lead=0)
_WILD = [1.2, 0.5, -0.2]   # a throw over the first base stands
_TWO_OUTS_EMPTY = dict(innings_selected=3, inning=3, half="top", outs=2, balls=0, strikes=0, runners="none")


def _pickoff_after(name: str, result: str, count: dict, first: dict, runners: str = "1") -> Scenario:
    return Scenario(
        f"pickoff_after_{name}", f"a pickoff throw to first, right after a {name.replace('_', ' ')}",
        both(dict(_ONE_OUT_EMPTY, outs=0, runners=runners, **count),
             [first, {"do": "at_bat", "pickoff": "FIRST", "field": {"inputs": []}}, {"do": "at_bat", "pitch": "curve"}]),
        [{"event": {"Result of AB": result}}], ["baserunning"])


def _runners_go_on_pickoff(name: str, about: str, situation: dict, pickoff: dict, expect: list[dict],
                           then: bool = True) -> Scenario:
    return Scenario(
        f"pickoff_{name}", about,
        both(dict(innings_selected=3, inning=3, **situation),
             [{"do": "at_bat", "steal": True, "field": {"inputs": []}, **pickoff}]
             + [{"do": "at_bat", "pitch": "curve"}] * then),
        expect, ["baserunning"], pen={"no_replays": True},
        known=[{"rule": "web", "about": "Rio Web can't store a game whose first event is a pickoff"}])


# The fielder who takes the throw at second throws on to third
_ON_TO_THIRD = {"pickoff": "SECOND", "field": {"inputs": [[45, ["A"], [0, 128]], [50, []]]}}


SCENARIOS: list[Scenario] = [
    _from_pr181("foul_runners_on", [{"event": {"Pitch/Contact/Contact Result - Primary": "Foul"}}],
                ["at-bat", "baserunning"]),
    _from_pr181("bases_loaded_walk", [{"event": {"Result of AB": "Walk (BB)", "Runner 3B/Runner Result Base": 4}}],
                ["at-bat", "baserunning"]),
    _from_pr181("caught_stealing_third_out", [{"event": _RUNNER_OUT}], ["baserunning", "game-flow"]),
    _from_pr181("caught_stealing_not_third_out", [{"event": _RUNNER_OUT}], ["baserunning"]),
    _from_pr181("pickoff_out", [{"event": _RUNNER_OUT}], ["baserunning"]),
    _from_pr181("game_ends_on_strikeout_no_replays", [{"event": {"Result of AB": "Strikeout"}}],
                ["at-bat", "game-flow"]),
    _from_pr181("walk_off", [{"check": "walk_off"}], ["game-flow", "at-bat"]),
    Scenario("walk_off_no_replays", "a single in the bottom of the last inning wins the game, with the client's Disable Replays on",
             both(_WALK_OFF, [_placed(0x2C0, 200, 150, field={"throw_to": "SECOND"})]),
             [{"check": "walk_off"}], ["game-flow"], pen={"no_replays": True}),
    _from_pr181("caught_stealing_mid_game_third_out", [{"event": _RUNNER_OUT}],
                ["baserunning", "game-flow"]),
    _from_pr181("runner_reaches_home_on_third_out", [{"event": {"Result of AB": "Strikeout"}}],
                ["baserunning"]),
    _from_pr181("fly_caught_runner_on_third", [{"event": {"Result of AB": {"in": ["Caught", "Caught line-drive"]}}}],
                ["at-bat", "baserunning", "fielding"]),
    _from_pr181("game_ends_on_strikeout", [{"event": {"Result of AB": "Strikeout"}}], ["at-bat", "game-flow"]),

    # Stats Level Up section 7's list
    Scenario("stolen_base", "a runner on first steals second safely",
             both(dict(innings_selected=3, inning=3, half="top", outs=1, runners="1", lead=4),
                  [{"do": "at_bat", "pitch": "change-up", "steal": True}]),
             [{"event": {"Runner 1B/Steal": {"not": "None"}, "Runner 1B/Out Type": "None",
                         "Runner 1B/Runner Result Base": {">=": 2}}}],
             ["baserunning"]),
    # Where each kind of out is made. The runners' own bases don't say: a runner who is forced or tagged
    # hasn't reached the base, and a batter can be past first when their fly is caught
    Scenario("outs_forced_and_caught", "a force at home with the bases loaded, a high fly caught once the batter is past "
                                       "first, and a force at second",
             both(dict(_ONE_OUT_EMPTY, outs=0, runners="1,2,3"),
                  [_placed(0x400, -40, 60, field={"throw_to": "HOME"}), _placed(0x400, 600, 130, field={"throw_to": "SECOND"}),
                   _placed(0x4C0, -20, 90, field={"throw_to": "SECOND"})]),
             [{"event": {"Runner 3B/Out Type": "Force"}}, {"event": {"Runner Batter/Out Type": "Caught"}},
              {"event": {"Runner 1B/Out Type": "Force"}}], ["fielding", "baserunning"]),
    Scenario("outs_tagged", "a runner steps off first and is tagged by the fielder on the base; the next one is chased "
                            "down between first and second",
             both(dict(_ONE_OUT_EMPTY, outs=0, runners="1"),
                  [{"do": "at_bat", "pickoff": "FIRST", "run": [[60, ["Y"]], [63, []], [500, []]], "field": {"inputs": []}},
                   _placed(0x400, 60, 170, field={"throw_to": "SECOND"}),
                   {"do": "at_bat", "pickoff": "FIRST", "steal": True, "run": [[40, ["X"]], [44, []], [500, []]],
                    "field": {"inputs": [[20, [], [56, 200]], [500, []]]}}]),
             [{"event": {"Outs": 0, "Runner 1B/Out Type": "Tag"}}, {"event": {"Outs": 1, "Runner 1B/Out Type": "Tag"}}],
             ["fielding", "baserunning"]),
    Scenario("double_play", "a ground ball turned into a double play",
             search(dict(innings_selected=3, inning=3, half="top", outs=0, runners="1"),
                    _swings(), lambda o: _runner_outs(o) >= 2, tries=12, max_takes=0),
             [{"event": {"Num Outs During Play": 2}}],
             ["fielding", "baserunning"]),
    Scenario("pause_mid_at_bat", "the game paused before the second pitch of an at bat, then resumed",
             fixed(dict(innings_selected=3, inning=3, half="top", outs=2, strikes=0, runners="1"),
                   [{"do": "take", "middle": True}, {"do": "take", "middle": True, "pause": True,
                                                     "pause_frames": 120}]),
             [{"event": {"Result of AB": "Strikeout"}}, {"stream": "web/ongoing_update", "writes": {">=": 2}}],
             ["pause", "web", "hud"]),
    # pyrio won't make a HUD the mercy rule would already have ended, so the CPU home team leads
    # by 9 and bats against the human: its next run ends the game
    Scenario("mercy", "the game ending early on the mercy rule",
             whole_game(dict(innings_selected=9, inning=4, half="bottom", outs=0, lead=9),
                        [{"check": "ended_early"}], tries=5),
             [{"check": "ended_early"}], ["game-flow"]),

    # What each fielder's batters by position could miss or count twice: a swap during the at bat, an inning
    # that ends on a pickoff so its batter leads off the next, and a last batter with nobody after them
    Scenario("batters_by_position", "a swap mid at bat, a pickoff for the third out, and the same batter up again next inning",
             both(dict(innings_selected=3, inning=2, half="bottom", outs=1, runners="2"),
                  [{"do": "at_bat", "pitch": "perfect"}, {"do": "at_bat", "pitch": "perfect", "swap": "UP"},
                   {"do": "at_bat", "pitch": "perfect"},
                   {"do": "at_bat", "pickoff": "SECOND", "steal": True,
                    "field": {"inputs": [[45, ["A"], [0, 128]], [50, []]]}},
                   *[_placed(0x4C0, -20, 90, field={"throw_to": "FIRST"})] * 3,
                   _placed(0x400, 400, 250)]),
             [{"event": {"Event Num": 2, "Result of AB": "Strikeout"}},
              {"event": {"Event Num": 3, "Outs": 2, "Result of AB": "None", "Runner 2B/Out Type": "Tag"}},
              {"event": {"Event Num": 7, "Half Inning": 1, "Result of AB": "HR"}}], ["game-flow", "fielding", "pause"]),
    Scenario("walk_off_walk", "a bases loaded walk wins the game",
             both(dict(innings_selected=3, inning=3, half="bottom", outs=0, balls=3, runners="1,2,3"),
                  [{"do": "at_bat", "pitch": "curve", "curve": "left"}]),
             [{"event": {"Result of AB": "Walk (BB)", "RBI": 1}}, {"game": {"Home Score": 1}}], ["game-flow"]),

    # On contact a runner drifts off the base, and one who's off it when the ball is caught has to go
    # back first. So: stop, back to third, and go once it's caught
    Scenario("sac_fly", "a runner tags up on a fly to center and scores from third",
             both(dict(_ONE_OUT_EMPTY, outs=0, runners="3"),
                  [_placed(0x400, 0x200, 140, field={"throw_to": "FIRST"},
                           run=[[32, ["X"]], [36, []], [70, ["X"]], [74, []], [222, ["Y"]], [600, []]])]),
             [{"event": {"Result of AB": "SacFly", "RBI": 1}}, {"target": "path.logFinalResults.sac_fly_stays_caught"}],
             ["at-bat", "baserunning"]),

    # Choosing the fielder, with the Gecko code that allows it
    *(Scenario(f"manual_select_{name}", f"a fielder picked with {button}, by Manual Fielder Select 4.0",
               both(_ONE_OUT_EMPTY, [_placed(0x400, 60, 150, field={"throw_to": "SECOND", "select": button})]),
               [{"event": {"Pitch/Contact/First Fielder/Fielder Manual Selected": label}}],
               ["fielding"], codes="manual_fielder_select_4.0.txt")
      for name, button, label in (("pitcher", "Y", "Pitcher"), ("catcher", "X", "Catcher"),
                                  ("closest_to_ball", "R", "Closest to Ball"),
                                  ("closest_to_drop", "L", "Closest to Drop"))),
    Scenario("wrong_manual_select", "the fielder closest to the ball picked with R, by the code Rio gives players now",
             both(_ONE_OUT_EMPTY, [_placed(0x400, 60, 150, field={"throw_to": "SECOND", "select": "R"})]),
             [{"event": {"Pitch/Contact/First Fielder/Fielder Manual Selected": {"not": "No Selected Char"}}}],
             ["fielding"], codes="manual_fielder_select.txt",
             known=[{"rule": "event", "event": {
                 "Pitch/Contact/First Fielder/Fielder Manual Selected": "Closest to Ball"},
                     "about": "The Manual Fielder Select code players have now numbers its buttons differently, so "
                              "R is recorded as Pitcher, Y as Catcher and X as Closest to Ball"}]),

    # Diddy's curves used to be DBs too: his pitches pass the mound a frame later than most. The last pitch is straight
    # again, so a curve that isn't forgotten before the next pitch shows
    Scenario("double_ball", "pitches from the middle of the mound: only the straight ones are DBs",
             both(dict(_ONE_OUT_EMPTY, balls=0, strikes=0,
                       roster_home=["Mario", "Luigi", "Peach", "Daisy", "Yoshi", "Birdo", "Wario", "Waluigi", "Diddy"]),
                  [{"do": "at_bat", "pitch": "curve"}, {"do": "at_bat", "pitch": "curve", "curve": "left"},
                   {"do": "at_bat", "pitch": "curve", "curve": "right"}, {"do": "at_bat", "pitch": "curve"}]),
             [{"event": {"Event Num": 0, "Pitch/DB": 1}}, {"event": {"Event Num": 3, "Pitch/DB": 1}},
              {"event": {"Event Num": 1, "Pitch/Ball Position - Strikezone": {"<=": -1}}},
              {"event": {"Event Num": 2, "Pitch/Ball Position - Strikezone": {">=": 1}}}], ["at-bat"]),

    # nan isn't JSON, so a tracker that writes it loses the whole game's file
    Scenario("lost_fielder", "a fielder whose position the game has lost (nan) catches a fly ball",
             both(_ONE_OUT_EMPTY, [_placed(0x400, 300, 130, field={"lost": 15})]),
             [{"event": {"Result of AB": "Caught", "Pitch/Contact/First Fielder/Fielder Position - X": None,
                         "Pitch/Contact/First Fielder/Fielder Position - Z": None}}],
             ["fielding"]),

    # A fly ball just over reach at the wall in right, where Mario plays
    Scenario("wall_jump", "the right fielder jumps off the wall and catches a fly ball",
             both(dict(_ONE_OUT_EMPTY, roster_home=["Bowser", "Bowser Jr", "Wario", "Waluigi", "Boo", "Mario", "Luigi",
                                                    "Toadette", "Magikoopa(B)"]),
                  [_placed(0x280, 360, 160, field={"wall_jump": True})]),
             [{"event": {"Result of AB": "Caught", "Pitch/Contact/First Fielder/Fielder Action": "Walljump",
                         "Pitch/Contact/First Fielder/Fielder Position - Y": {">=": 1}}}],
             ["fielding"]),

    # A throw that leaves the field: the game gives everyone two bases from where they were at the throw
    Scenario("ball_dead", "a throw goes into the stands once the batter is on first, and everyone gets two bases",
             both(dict(_ONE_OUT_EMPTY, runners="2"),
                  [_placed(0x2C0, 60, 150, field={"throw_to": "SECOND", "hold": "runner 0 first", "wild": _WILD})]),
             [{"event": {"Dead Ball Reason": "Ball Dead", "Runner Batter/Runner Result Base": 3}}], ["fielding", "baserunning"]),
    Scenario("ball_dead_before_first", "a throw goes into the stands before the batter is on first: the batter gets "
                                       "second and the runner from first third, though both have gone on since",
             both(dict(_ONE_OUT_EMPTY, runners="1"),
                  [_placed(0x2C0, 60, 150, field={"throw_to": "SECOND", "wild": _WILD})]),
             [{"event": {"Dead Ball Reason": "Ball Dead"}}], ["fielding", "baserunning"]),
    Scenario("ball_dead_runner_reaches_home", "a throw goes into the stands with a runner on third, who gets home, and "
                                              "the batter on second",
             both(dict(_ONE_OUT_EMPTY, runners="1"),
                  [_placed(0x2C0, 60, 150, run=[[20, ["Y"]], [400, []]],
                           field={"throw_to": "SECOND", "hold": "runner 0 second", "wild": _WILD})]),
             [{"event": {"Dead Ball Reason": "Ball Dead", "RBI": 2}}], ["fielding", "baserunning"]),
    # The game scores no more runners once the winning run is in
    Scenario("ball_dead_walk_off", "a throw goes into the stands with runners on second and third, and the run from "
                                   "third wins the game",
             both(dict(_WALK_OFF, runners="2,3"),
                  [_placed(0x2C0, 60, 150, field={"throw_to": "SECOND", "wild": _WILD})]),
             [{"event": {"Dead Ball Reason": "Ball Dead"}}, {"check": "walk_off"}], ["fielding", "baserunning"]),
    Scenario("ground_rule_double_walk_off", "a ground-rule double with runners on second and third, and the run from "
                                            "third wins the game",
             both(dict(_WALK_OFF, runners="2,3", outs=0, balls=1, strikes=2, batter=8, stars=(4, 1), stadium=4,
                       seed=140430, home_player="Bullpen2"),
                  [{"do": "at_bat", "pitch": "charged star", "curve": "right", "field": {"throw_to": None},
                    "swing": {"kind": "slap", "contact_frame": 6, "direction": "push", "aim": 100,
                              "hit": [952, 251, 228]}}]),
             [{"event": {"Dead Ball Reason": "Ground Rule Double", "RBI": 1}}, {"check": "walk_off"}],
             ["at-bat", "baserunning"]),
    Scenario("ball_dead_steal", "the catcher throws the ball away on a double steal: the runner from second scores and "
                                "the one from first gets third",
             both(dict(_ONE_OUT_EMPTY, runners="1,2"),
                  [{"do": "at_bat", "pitch": "curve", "curve": "left", "steal": True,
                    "field": {"throw_to": "THIRD", "wild": _WILD}}, {"do": "at_bat", "pitch": "curve"}]),
             [{"event": {"Dead Ball Reason": "Ball Dead", "Result of AB": "None", "Runner 2B/Steal": {"not": "None"}}}],
             ["fielding", "baserunning"]),
    # Ball four with an empty base behind a stealing runner: they aren't forced, and the game leaves them
    # where they got to instead of giving them two bases
    Scenario("ball_dead_walk", "the catcher throws the ball away on ball four, with the runner on first stealing: the "
                               "runner from third scores and the one from first only gets second",
             both(dict(_ONE_OUT_EMPTY, runners="1,3", balls=3),
                  [{"do": "at_bat", "pitch": "curve", "curve": "left", "steal": True,
                    "field": {"throw_to": "SECOND", "wild": _WILD}}, {"do": "at_bat", "pitch": "curve"}]),
             [{"event": {"Dead Ball Reason": "Ball Dead", "Result of AB": "Walk (BB)"}}],
             ["fielding", "baserunning"]),
    Scenario("ball_dead_pickoff", "the pitcher throws a pickoff away, and the runner on first gets third",
             both(dict(_ONE_OUT_EMPTY, runners="1"),
                  [{"do": "at_bat", "pitch": "curve"}, {"do": "at_bat", "pickoff": "FIRST", "field": {"wild": _WILD}},
                   {"do": "at_bat", "pitch": "curve"}]),
             [{"event": {"Event Num": 2, "Runner 3B/Out Type": "None"}}], ["fielding", "baserunning"]),

    # A pickoff thrown to the next batter: until the pitch, the game still holds the last one's result, which
    # isn't the pickoff's. With the bases loaded, giving it to the pickoff would score a run too
    _pickoff_after("walk", "Walk (BB)", dict(balls=3, strikes=0), {"do": "at_bat", "pitch": "curve", "curve": "left"}),
    _pickoff_after("hit_by_pitch", "Walk (HBP)", dict(balls=0, strikes=0),
                   {"do": "at_bat", "pitch": "curve", "curve": "right"}, runners="1,2"),
    _pickoff_after("strikeout", "Strikeout", dict(balls=0, strikes=2), {"do": "at_bat", "pitch": "perfect"}),
    # The game keeps that batter's RBI too, and gives none for a run on the pickoff
    Scenario("pickoff_walk_off_after_an_rbi", "a walk ties the game, then the winning run steals home on a pickoff",
             both(dict(innings_selected=3, inning=3, half="bottom", outs=1, balls=3, runners="1,2,3", lead=-1),
                  [{"do": "at_bat", "pitch": "curve", "curve": "left"},
                   {"do": "at_bat", "pickoff": "THIRD", "steal": True, "field": {"inputs": []}}]),
             [{"event": {"Result of AB": "Walk (BB)", "RBI": 1}}, {"check": "walk_off"}], ["baserunning", "game-flow"],
             pen={"no_replays": True}),

    # The runners go on a pickoff. The game puts them back on the bases they start the next at-bat from
    # before it clears the pickoff, so a tracker that reads them until then loses the bases they took
    _runners_go_on_pickoff(
        "all_advance", "three runners each take a base on a pickoff throw to first, and one scores",
        dict(half="top", outs=0, runners="1,2,3", lead=5), {"pickoff": "FIRST"},
        [{"event": {"Event Num": 1, "Away Score": 1, "Runner 2B/Out Type": "None", "Runner 3B/Out Type": "None"}}]),
    _runners_go_on_pickoff(
        "one_out_one_safe", "a runner is tagged out at third on a pickoff while the one behind takes second",
        dict(half="top", outs=0, runners="1,2", lead=5), _ON_TO_THIRD,
        [{"event": {"Event Num": 0, "Runner 2B/Out Type": "Tag", "Runner 1B/Out Type": "None"}},
         {"event": {"Event Num": 1, "Outs": 1, "Runner 2B/Out Type": "None"}}]),
    _runners_go_on_pickoff(
        "runner_goes_back", "the runner on first runs halfway to second during a pickoff to third, and goes back",
        dict(half="top", outs=0, runners="1,3", lead=5),
        {"pickoff": "THIRD", "steal_stick": [128, 255],
         "run": [[60, ["X"]], [64, []], [70, ["X"]], [74, []], [80, ["X"]], [84, []]]},
        [{"event": {"Event Num": 1, "Outs": 0, "Runner 1B/Out Type": "None", "Runner 3B/Out Type": "None"}}]),
    _runners_go_on_pickoff(
        "walk_off", "the winning run steals home on a pickoff, and the runner on first reaches second after it",
        dict(half="bottom", outs=1, runners="1,3", lead=0), {"pickoff": "THIRD"}, [{"check": "walk_off"}], then=False),
    # The game counts steals when the play is over, and the second runner home is off the field by then
    _runners_go_on_pickoff(
        "walk_off_second_runner_home", "the winning run steals home on a pickoff, and the runner behind it gets home too late",
        dict(half="bottom", outs=2, runners="2,3", lead=0, strikes=1, batter=2, seed=138828),
        {"pickoff": "FIRST", "steal": False, "field": {"inputs": [[30, ["A"], None], [58, []]]},
         "run": [[8, ["X"], [0, 128]], [34, []], [64, ["Y"], [0, 128]], [88, []]]},
        [{"check": "walk_off"}, {"event": {"Event Num": 0, "Runner 3B/Runner Result Base": 4}}], then=False),
    _runners_go_on_pickoff(
        "last_out", "a pickoff play ends the game: a runner is tagged out at third for the last out",
        dict(half="top", outs=2, runners="1,2", lead=4), _ON_TO_THIRD,
        [{"event": {"Event Num": 0, "Outs": 2, "Runner 2B/Out Type": "Tag"}}], then=False),

    # The game doesn't clear its steal until the next batter is up. A tracker that waits for that misses
    # the change of batter and loses the whole next at bat, as 2.2.0 did
    Scenario("strikeout_stealing", "a strikeout with a runner stealing second safely, then the next batter's at bat",
             both(dict(_ONE_OUT_EMPTY, outs=0, runners="1", strikes=2), [{"do": "at_bat", "pitch": "perfect", "steal": True}]),
             [{"event": {"Result of AB": "Strikeout", "Runner 1B/Steal": {"not": "None"},
                         "Runner 1B/Runner Result Base": 2}}], ["at-bat", "baserunning"]),
    Scenario("strikeout_caught_stealing", "a strikeout with a runner caught stealing second, then the next batter's at bat",
             fixed(dict(innings_selected=3, inning=3, half="top", outs=0, strikes=2, runners="1"),
                   [{"do": "steal", "when": "release", "delay": 0, "middle": True}]),
             [{"event": {"Result of AB": "Strikeout", **_RUNNER_OUT}}], ["at-bat", "baserunning"]),
    Scenario("walk_stealing", "a walk with a runner on second stealing third, then the next batter's at bat",
             both(dict(_ONE_OUT_EMPTY, runners="2", balls=3), [{"do": "at_bat", "pitch": "curve", "curve": "left", "steal": True}]),
             [{"event": {"Result of AB": "Walk (BB)", "Runner 2B/Steal": {"not": "None"}}}], ["at-bat", "baserunning"]),

    # A runner who gets home on the play that ends the inning. A force takes the run off, but not one
    # the game had already counted, and a tag leaves it
    Scenario("force_third_out_no_run", "the runner from third gets home, then the batter is forced out at first to end the inning",
             both(dict(_TWO_OUTS_EMPTY, runners="3", lead=6),
                  [_placed(0x540, -10, 100, steal=True, field={"throw_to": "FIRST", "hold": "runner 3 home"})]),
             [{"event": {"Runner Batter/Out Type": "Force", "RBI": 0}}, {"game": {"Away Score": 0}}], ["baserunning"]),
    # The game replays this one, and puts back the score from before the play to do it
    Scenario("tag_third_out_run_scores", "the runner from third scores, then the one from second is tagged out at home to end the inning",
             both(dict(innings_selected=3, inning=2, half="bottom", outs=2, runners="2,3", lead=0),
                  [_placed(0x540, 30, 150, run=[[20, ["Y"]], [600, []]], field={"throw_to": "HOME", "hold": "runner 3 home"})]),
             [{"event": {"Runner 2B/Out Type": "Tag", "RBI": 1}}, {"game": {"Home Score": 1}}], ["baserunning"]),
    Scenario("double_play_run_scores", "the runner from third scores before a double play: the one from second is tagged, "
                                       "then a slow batter is forced out at first to end the inning",
             both(dict(_ONE_OUT_EMPTY, runners="2,3", captains=(4, 0), roster_away=pr181.FAST_ON_BASE_SLOW_AT_BAT),
                  [_placed(0x5A0, -10, 120, steal=True, steal_stick=[128, 0],
                           field={"inputs": [[80, [], [230, 230]], [144, ["A"], [255, 128]], [149, []],
                                             [154, ["A"], [255, 128]], [159, []]]})]),
             [{"event": {"Runner 2B/Out Type": "Tag", "Runner Batter/Out Type": "Force", "RBI": 1}},
              {"game": {"Away Score": 1}}], ["baserunning", "fielding"]),
    # The game drops its swing flag when a swing ends, and an early one ends before the ball arrives. Each
    # kind of early swing, then pitches that are taken after them, and last a bunt after a star swing
    Scenario("early_swings", "swings that are over before the ball arrives, and the pitches after them",
             both(dict(_ONE_OUT_EMPTY, outs=0, strikes=2, stars=(5, 5)),
                  [_offer(_SLAP_EARLY),
                   _offer([[0, ["A"]], [30, []]], pitch="change-up", curve="left"),
                   _offer([[30, ["A", "R"]], [32, ["R"]], [35, []]], curve="left"),
                   {"do": "at_bat", "pitch": "curve", "curve": "left", "bunt": {"pull_back": True}},
                   _offer(_SLAP_EARLY, curve="left"),
                   {"do": "at_bat", "pitch": "curve"},
                   _offer([[0, ["A", "R"]], [2, ["R"]], [5, []], [68, ["B"]], [400, []]], pitch="change-up",
                          field={"throw_to": "FIRST"})]),
             [{"event": {"Result of AB": "Strikeout", "Pitch/In Strikezone": 1}},
              {"event": {"Result of AB": "Strikeout", "Pitch/In Strikezone": 0}},
              {"event": {"Balls": 1, "Strikes": 2, "Away Stars": 4}},
              {"event": {"Strikes": 1, "Pitch/Contact/Contact Result - Primary": {"in": ["Fair", "Fielded"]}}}], ["at-bat"]),
    Scenario("hit_by_pitch_swings", "a batter hit by the pitch after an early swing, and one who swings after being hit",
             both(dict(innings_selected=3, inning=3, half="bottom", outs=1, balls=1, strikes=1, lead=-6, stars=(2, 3), seed=203385),
                  [_offer([[12, ["A"]], [14, []]], curve="left"), _offer([[126, ["A"]], [128, []]], curve="right")]),
             [{"event": {"Result of AB": "Walk (HBP)", "Balls": 1, "Strikes": 1}},
              {"event": {"Result of AB": "Walk (HBP)", "Runner 1B/Runner Result Base": 2, "Pitch/Type of Swing": "None"}}],
             ["at-bat"]),
    Scenario("cpu_bunt_pulled_back", "a CPU batter shows a bunt and pulls it back, on pitches that are balls",
             both(dict(innings_selected=3, inning=3, half="bottom", outs=0, lead=-1, runners="1", strikes=2, seed=7,
                       home_player="CPU"),
                  [{"do": "at_bat", "pitch": "perfect"}, *[{"do": "at_bat", "pitch": "curve", "curve": "left"}] * 3]),
             [{"event": {"Result of AB": "None", "Outs": 1, "Balls": 1, "Pitch/In Strikezone": 0}}], ["at-bat"]),
    Scenario("pickoff_thrown_away", "the pitcher throws a pickoff into the stands, and the runner on second scores; the "
                                    "next pickoff's ball stays in play",
             both(dict(_ONE_OUT_EMPTY, runners="1,2"),
                  [{"do": "at_bat", "pitch": "curve"}, {"do": "at_bat", "pickoff": "FIRST", "field": {"wild": [1.2, 0.5, -0.2]}},
                   {"do": "at_bat", "pickoff": "THIRD", "field": {"inputs": []}}, {"do": "at_bat", "pitch": "curve"}]),
             [{"event": {"Event Num": 2, "Away Score": 1, "Runner 3B/Out Type": "None", "Dead Ball Reason": "N/A"}}],
             ["fielding", "baserunning"]),

    # The game only gives a reason to a foul that leaves the field, and none to a home run that doesn't
    Scenario("dead_ball_reasons", "a foul bunt for strike three, a foul that stays on the field with the runner stealing "
                                  "and one into the stands, then a home run inside the park",
             both(dict(_ONE_OUT_EMPTY, runners="1", strikes=2),
                  [{"do": "at_bat", "pitch": "curve", "bunt": {"aim": 198}, "field": {"throw_to": None}},
                   _placed(0x080, -10, 90, field={"throw_to": None}, steal=True),
                   _placed(0, 300, 200, field={"throw_to": None}),
                   _placed(0x2C0, 60, 150, field={"inputs": []}, run=[[20, ["Y"]], [900, []]])]),
             [{"event": {"Event Num": 0, "Pitch/Contact/Contact Result - Primary": "Foul", "Result of AB": "Strikeout"}},
              {"event": {"Event Num": 1, "Pitch/Contact/Contact Result - Primary": "Foul", "Runner 1B/Steal": {"not": "None"}}},
              {"event": {"Event Num": 2, "Dead Ball Reason": "Foul Ball"}},
              {"event": {"Event Num": 3, "Result of AB": "HR", "Dead Ball Reason": "N/A"}}],
             ["at-bat", "baserunning"]),

    # Trading places in the field, on the pause menu
    Scenario("fielder_swap", "the pitcher and shortstop trade places, and the new pitcher catches a pop-up",
             both(_ONE_OUT_EMPTY, [_placed(0x400, 0x380, 90, field={"throw_to": "FIRST"}, swap="UP")]),
             [{"event": {"Pitch/Contact/First Fielder/Fielder Swap": 1}}], ["fielding", "pause"]),
    # First without a swap, so the answer key knows who pitched to the batter before. Then a bobble, the next batter,
    # and for the other team a pick-up and a swap back that lasts for a second pitch
    Scenario("fielder_swap_grounder", "both teams' pitchers trade places with the shortstop, and the new ones field ground balls",
             both(dict(_ONE_OUT_EMPTY, inning=2, outs=0),
                  [_GROUNDER, dict(_GROUNDER, swap="UP", bobble=True), _GROUNDER,
                   _GROUNDER, dict(_GROUNDER, swap="UP"), {"do": "at_bat", "pitch": "curve", "curve": "left", "swap": "UP"},
                   _GROUNDER]),
             [{"event": {"Half Inning": 0, "Pitcher Roster Loc": 2, "Pitch/Contact/First Fielder/Fielder Position": "P",
                         "Pitch/Contact/First Fielder/Fielder Bobble": {"not": "None"}}},
              {"event": {"Half Inning": 1, "Pitcher Roster Loc": 2, "Pitch/Contact/First Fielder/Fielder Position": "P",
                         "Pitch/Contact/First Fielder/Fielder Bobble": "None"}},
              {"event": {"Half Inning": 1, "Pitcher Roster Loc": 8, "Balls": 1,
                         "Pitch/Contact/First Fielder/Fielder Position": "P"}}],
             ["fielding", "pause"]),

    # Results of an at bat
    Scenario("single", "a single",
             both(dict(_TWO_OUTS_EMPTY, lead=4), [_placed(0x2C0, 60, 150, field={"throw_to": "SECOND"})]),
             [{"event": {"Result of AB": "Single"}}], ["at-bat", "fielding", "hud"]),
    Scenario("double", "a double", search(_TWO_OUTS_EMPTY, _swings(), _result("DOUBLE"), tries=10, max_takes=0),
             [{"event": {"Result of AB": "Double"}}], ["at-bat"]),
    Scenario("triple", "a triple", search(_TWO_OUTS_EMPTY, _swings(), _result("TRIPLE"), tries=15, max_takes=0),
             [{"event": {"Result of AB": "Triple"}}], ["at-bat"]),
    Scenario("home_run", "a home run", search(_TWO_OUTS_EMPTY, _swings(), _result("HOME_RUN"), tries=15, max_takes=0),
             [{"event": {"Result of AB": "HR"}}], ["at-bat", "baserunning"]),
    Scenario("strikeout_swinging", "strike three on a swing and a miss",
             search(dict(_TWO_OUTS_EMPTY, strikes=2), _swings(delays=range(0, 25, 3), sticks=False),
                    _result("STRIKEOUT"), tries=4, max_takes=0),
             [{"event": {"Result of AB": "Strikeout", "Pitch/Type of Swing": {"not": "None"}}}],
             ["at-bat"]),
    Scenario("bunt", "a bunt put in play",
             search(dict(innings_selected=3, inning=3, half="top", outs=1, runners="1"),
                    _swings(button="B", delays=range(0, 45, 3), sticks=False),
                    lambda o: bool(o["contact"]) and not o["foul"], tries=6, max_takes=0),
             [{"event": {"Pitch/Type of Swing": "Bunt"}}], ["at-bat"]),
    Scenario("sac_fly", "a fly ball caught with the runner on third tagging up and scoring",
             search(dict(innings_selected=3, inning=3, half="top", outs=1, runners="3"),
                    _swings(), lambda o: o["caught"] and not o["foul"] and o["runs"] == 1, tries=15, max_takes=0),
             [{"event": {"Result of AB": {"in": ["Caught", "Caught line-drive"]}, "RBI": 1}}],
             ["at-bat", "baserunning", "fielding"]),
    Scenario("force_out", "a ground ball with a force out at second",
             search(dict(innings_selected=3, inning=3, half="top", outs=1, runners="1"),
                    _swings(), lambda o: 2 in o["runner_outs"].get("Runner1OutType", []), tries=12, max_takes=0),
             [{"event": {"Runner 1B/Out Type": "Force"}}], ["fielding", "baserunning"]),

    # Whole games
    Scenario("extra_innings", "a tied game going to extra innings",
             whole_game(dict(innings_selected=3, inning=3, half="top", outs=2, strikes=2, lead=0),
                        [{"check": "extra_innings"}], tries=10),
             [{"check": "extra_innings"}], ["game-flow"]),
    Scenario("one_inning_game", "a one-inning game from its first pitch: the human bats, then pitches to the CPU",
             whole_game(dict(innings_selected=1, inning=1, half="top", outs=0, lead=0),
                        [{"event": {"Half Inning": 1, "Result of AB": {"not": "Strikeout"}}}], tries=5),
             [{"event": {"Half Inning": 1, "Result of AB": {"not": "Strikeout"}}}],
             ["game-flow", "at-bat"]),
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
        game = games.Game(sc.name, sc.about, plan, sc.pen, sc.expect, sc.categories, sc.made_by, sc.known)
        game.save(work)  # work/<name>, laid out as in games/
        if sc.codes:
            shutil.copyfile(CODES_DIR / sc.codes, game.folder / "codes.txt")
        shutil.copyfile(hud_path, game.folder / "hud.json")
        run = games.record(game, Path(binary), work / "check", "check")
        if run.error:
            raise BullpenError(f"the game didn't play from a fresh boot: {run.error}")
        failures = games.check_expectations(game, run.writes(), run.log())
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
