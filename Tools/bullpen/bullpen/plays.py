"""Plays by name, to start from instead of from nothing: a situation and the steps that make the play.

    play = plays.get("grounder_to_short")           # the library's, or any kept game's (games/)
    play = play.edit("situation.outs=2").edit("plan.0.field.throw_to=HOME")

lab.py runs, edits, searches and branches from them. Every play in the library is played by both
teams' controllers, so nothing in it hangs on what a CPU does.
"""

from __future__ import annotations

import copy
import itertools
import json
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import games, hud
from .client import BullpenError

FIRST, SECOND, THIRD, HOME = [255, 128], [128, 255], [0, 128], [128, 0]     # the stick toward each base
GO, BACK = [[20, ["Y"]], [600, []]], [[20, ["X"]], [600, []]]               # "run": every runner on, or back
TAKE = {"do": "at_bat", "pitch": "curve"}                                   # a strike
BALL = {"do": "at_bat", "pitch": "curve", "curve": "left"}                  # a ball


@dataclass
class Play:
    name: str
    about: str
    plan: list[dict]
    situation: dict | None = None
    """hud.boot_hud's arguments; None for a kept game that only has its HUD."""
    hud: dict | None = None
    pen: dict = field(default_factory=lambda: {"no_replays": True})

    def edit(self, change: str) -> "Play":
        """With one part changed: "situation.outs=2", "plan.0.field.throw_to=HOME", "plan.0.steal=true",
        "hud.Outs=2" (a kept game's HUD) or "pen.no_replays=false". The value is JSON, or else text.
        "plan.0.run=" with nothing after it takes that part out."""
        path, eq, text = change.partition("=")
        keys = path.split(".")
        if not eq or keys[0] not in ("situation", "plan", "hud", "pen"):
            raise BullpenError(f"{change}: write situation.x=, plan.0.x=, hud.x= or pen.x=")
        if getattr(self, keys[0]) is None:
            raise BullpenError(f"{self.name} has no {keys[0]} to change" +
                               ("; change hud.<key> instead" if keys[0] == "situation" else ""))
        new = replace(self, name=f"{self.name} {change}", **{keys[0]: copy.deepcopy(getattr(self, keys[0]))})
        try:
            value = json.loads(text) if text else None
        except ValueError:
            value = text
        at: Any = new.__dict__
        try:
            for key in keys[:-1]:
                at = at[int(key)] if isinstance(at, list) else at.setdefault(key, {})
            last = int(keys[-1]) if isinstance(at, list) else keys[-1]
            if len(keys) == 1:
                at[last] = value
            elif not text:
                del at[last]
            elif isinstance(at, list) and last == len(at):
                at.append(value)
            else:
                at[last] = value
        except (KeyError, IndexError, ValueError, TypeError, AttributeError):
            raise BullpenError(f"{self.name} has no {path}") from None
        return new

    def vary(self, changes: list[str]) -> "list[Play]":
        """One play for each combination of the changes' values, which "|" separates:
        "situation.half=top|bottom"."""
        options = [[f"{path}={v}" for v in values.split("|")]
                   for path, _, values in (c.partition("=") for c in changes)]
        out = []
        for combination in itertools.product(*options):
            play = self
            for change in combination:
                play = play.edit(change)
            out.append(play)
        return out

    def boot(self) -> dict:
        """The HUD it starts from."""
        if self.situation is None:
            if self.hud is None:
                raise BullpenError(f"{self.name} starts from the menus, which the lab doesn't do")
            return self.hud
        situation = {k: tuple(v) if k in ("score", "captains", "stars", "logos") and v else v
                     for k, v in self.situation.items() if v is not None}
        with tempfile.TemporaryDirectory(prefix="bullpen-play-") as tmp:
            path = hud.boot_hud(Path(tmp), **{"home_player": "Bullpen 2", **situation})
            return json.loads(path.read_text(encoding="utf-8"))

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None and (k != "hud" or self.situation is None)}


def _s(runners: str = "none", outs: int = 0, **more: Any) -> dict:
    """The second inning of three, tied, so that one play doesn't end the game."""
    return {"innings_selected": 3, "inning": 2, "half": "top", "lead": 0, "outs": outs, "runners": runners, **more}


def hit(direction: int, launch: int, power: int, throw_to: str | None = "SECOND", hold: str | None = None,
        **step: Any) -> dict:
    """A placed hit: direction 0x200 is down the first base line, 0x400 to center, 0x600 to third."""
    return {"do": "at_bat", "pitch": "curve", "swing": {"aim": 100, "hit": [direction, launch, power]},
            "field": {"throw_to": throw_to, **({"hold": hold} if hold else {})}, **step}


def _library() -> dict[str, Play]:
    short, second, fly = (0x4C0, -20, 90), (0x340, -20, 100), (0x400, 600, 130)
    last = {"inning": 3, "half": "bottom"}
    rows = [
        ("single_to_center", "a single to center", _s(), hit(0x400, 60, 170)),
        ("single_scores_from_third", "a run-scoring single", _s("3"), hit(0x400, 60, 170)),
        ("home_run", "a grand slam to center", _s("1,2,3"), hit(0x400, 400, 250)),
        ("fly_out", "a high fly to center, caught", _s(), hit(*fly)),
        ("grounder_to_short", "a grounder to short, thrown to first", _s(), hit(*short, "FIRST")),
        ("grounder_to_second", "a grounder to second, thrown to first", _s(), hit(*second, "FIRST")),
        ("grounder_throw_home", "a grounder with a runner on third going home, thrown there", _s("3"),
         hit(*short, "HOME", run=GO)),
        ("force_at_second", "a grounder with a runner on first, thrown to second", _s("1"), hit(*short)),
        ("force_ends_inning", "the runner from third is home before the force at first, so no run counts", _s("1,2,3", 2),
         hit(*short, "FIRST", "runner 3 home", steal=True)),
        ("tagged_out_stretching", "the batter is safe at first, goes on, and is thrown out", _s("3"),
         hit(0x540, 30, 150, "SECOND", "runner 0 first", run=GO)),
        ("bobbled_grounder", "the first fielder to reach a grounder drops it", _s("2,3"),
         hit(*short, "FIRST", bobble=True)),
        ("thrown_away", "a throw over the first base stands: the ball is dead", _s("1"),
         hit(0x2C0, 60, 150) | {"field": {"throw_to": "SECOND", "wild": [1.2, .5, -.2]}}),
        ("inside_the_park_home_run", "nobody fields it and the batter keeps running", _s("1"),
         hit(0x2C0, 60, 150) | {"field": {"inputs": []}, "run": [[20, ["Y"]], [900, []]]}),
        ("foul_on_the_field", "a foul that rolls and stays on the field", _s("1"), hit(0x080, -10, 90, None)),
        ("foul_into_the_stands", "a foul that leaves the field", _s("1"), hit(0x000, 300, 200, None)),
        ("foul_bunt_strikeout", "a foul bunt for strike three", _s("1", strikes=2),
         {"do": "at_bat", "pitch": "curve", "bunt": {"aim": 190}, "field": {"throw_to": None}}),
        ("strikeout", "", _s(strikes=2), {**TAKE, "pitch": "perfect"}),
        ("walk", "", _s("1", balls=3), BALL),
        ("walk_forces_in_run", "a bases loaded walk", _s("1,2,3", balls=3), BALL),
        ("ball", "a pitch that's a ball, taken", _s(), BALL),
        ("steal", "a runner steals second on a ball", _s("1"), {**BALL, "steal": True}),
        ("steal_home", "a runner on third goes on a ball", _s("3"), {**BALL, "steal": True}),
        ("strikeout_steal", "the runner on first goes on strike three", _s("1", strikes=2),
         {**TAKE, "pitch": "perfect", "steal": True}),
        ("pickoff", "a throw to first with the runner standing there", _s("1"),
         {"do": "at_bat", "pickoff": "FIRST", "field": {"inputs": []}}),
        ("pickoff_runner_goes", "the runner on first breaks as the pitcher throws over", _s("1"),
         {"do": "at_bat", "pickoff": "FIRST", "steal": True, "field": {"inputs": []}}),
        ("walk_off_single", "a hit wins the game with a runner on third", _s("3", **last), hit(0x400, 60, 170)),
        ("walk_off_walk", "a bases loaded walk wins the game", _s("1,2,3", balls=3, **last), BALL),
        ("walk_off_home_run", "a home run wins the game", _s("1", **last), hit(0x400, 400, 250)),
    ]
    return {name: Play(name, about or name.replace("_", " "), [step], situation) for name, about, situation, step in rows}


LIBRARY = _library()


def of_game(game: games.Game) -> Play:
    """A kept game as a play. Its situation can be changed when game.json says how it was made."""
    made = game.made_by
    situation = made.get("situation")
    boot = json.loads(game.hud.read_text(encoding="utf-8")) if game.hud.exists() else None
    if game.pen.get("netplay"):
        raise BullpenError(f"{game.name} is played over netplay, which the lab doesn't do")
    codes = game.folder / "codes.txt"
    return Play(game.name, game.about, copy.deepcopy(game.plan), copy.deepcopy(situation), boot,
                {"no_replays": False, **game.pen, **({"codes": str(codes)} if codes.exists() else {})})


def get(name: str) -> Play:
    """The library's, a kept game's, or one saved in a .json file (lab.py --save)."""
    if name.endswith(".json"):
        return Play(**json.loads(Path(name).read_text(encoding="utf-8")))
    if name in LIBRARY:
        return copy.deepcopy(LIBRARY[name])
    if (games.GAMES_DIR / name / "game.json").exists():
        return of_game(games.load(games.GAMES_DIR / name))
    near = [n for n in [*LIBRARY, *(p.name for p in games.GAMES_DIR.iterdir())] if name.split("_")[0] in n]
    raise BullpenError(f"no play or kept game is called {name}" + (f"; near it: {', '.join(near[:8])}" if near else ""))
