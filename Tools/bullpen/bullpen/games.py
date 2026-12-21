"""The fixed games the stat tracker's output is compared on, kept in Tools/bullpen/games.

Each game is a folder:
  hud.json    the HUD it boots from
  game.json   {"about": what it's for,
               "plan": the steps for each pitch (see play.py), then the game is played out,
               "pen": options for the emulator, e.g. {"no_replays": true},
               "expect": what the decoded stat file must show, so the game still tests what
                         it's for (see check_expectations),
               "categories": what kind of game it is, from CATEGORIES, e.g. ["baserunning"];
                         compare --category picks games by these,
               "made_by": how it was made (scenarios.py)}

The same HUD and plan replay the same game on any build whose game code hasn't changed, so
nothing is searched for when the games are run: scenarios.py found the plans once.
"""

from __future__ import annotations

import fnmatch
import json
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import capture, jsondiff, play
from .client import Bullpen, BullpenError

# What kind of game each is, so a run can take only the games a change touches. The testing
# inventory's items use the same names (and "roster" for characters, stadiums and logos).
CATEGORIES = ("at-bat", "baserunning", "fielding", "game-flow", "pause", "hud", "web")

GAMES_DIR = Path(__file__).resolve().parents[1] / "games"


@dataclass
class Game:
    name: str
    about: str
    plan: list[dict]
    pen: dict = field(default_factory=dict)
    expect: list[dict] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)
    made_by: dict = field(default_factory=dict)
    folder: Path | None = None

    @property
    def hud(self) -> Path:
        return Path(self.folder) / "hud.json"

    def save(self, games_dir: Path = GAMES_DIR) -> Path:
        folder = Path(games_dir) / self.name
        folder.mkdir(parents=True, exist_ok=True)
        data = {"about": self.about, "plan": self.plan, "pen": self.pen, "expect": self.expect,
                "categories": self.categories, "made_by": self.made_by}
        (folder / "game.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        self.folder = folder
        return folder


def load(folder: Path) -> Game:
    folder = Path(folder)
    data = json.loads((folder / "game.json").read_text(encoding="utf-8"))
    if not (folder / "hud.json").exists():
        raise BullpenError(f"{folder.name} has no hud.json")
    return Game(name=folder.name, about=data.get("about", ""), plan=data.get("plan", []),
                pen=data.get("pen", {}), expect=data.get("expect", []), categories=data.get("categories", []),
                made_by=data.get("made_by", {}), folder=folder)


def load_all(games_dir: Path = GAMES_DIR, only: list[str] | None = None) -> list[Game]:
    games = [load(f) for f in sorted(Path(games_dir).iterdir()) if (f / "game.json").exists()]
    if only:
        missing = set(only) - {g.name for g in games}
        if missing:
            raise BullpenError(f"no game named {', '.join(sorted(missing))} in {games_dir}")
        games = [g for g in games if g.name in only]
    return games


# ---- Playing a game ----

@dataclass
class Run:
    """One game played on one build."""
    game: str
    label: str
    capture_dir: Path
    user_dir: Path
    seconds: float = 0.0
    error: str | None = None
    disk_problems: list[str] = field(default_factory=list)

    def writes(self) -> list[capture.Write]:
        return capture.load(self.capture_dir)


def record(game: Game, binary: Path, out_dir: Path, label: str) -> Run:
    """Play the game from a fresh boot on one build, capturing everything the tracker writes, into
    out_dir/<label>/ (capture/, user/ and the emulator's logs)."""
    run_dir = Path(out_dir) / label
    shutil.rmtree(run_dir, ignore_errors=True)
    run = Run(game.name, label, run_dir / "capture", run_dir / "user")
    start = time.time()
    try:
        pen = Bullpen(hud=str(game.hud), log_dir=run_dir, user_dir=run.user_dir,
                      capture=run.capture_dir, **game.pen)
        pen.binary = Path(binary)
        with pen:
            play.play_plan(pen, game.plan)
            play.finish_game(pen)
            # The stat file is the last thing written; give the encoded file and the
            # populate_db payload, a frame or so later, time to land
            pen.run(frames=60)
    except BullpenError as e:
        run.error = str(e).splitlines()[0]
    run.seconds = round(time.time() - start, 1)
    if run.error is None:
        run.disk_problems = capture.check_against_disk(run.writes(), run.user_dir)
    return run


# ---- Expectations ----
#
# Each is one of
#   {"event": {<path>: <want>, ...}}   some event in the decoded stat file matches every path
#   {"game": {<path>: <want>, ...}}    the decoded stat file's top level matches
#   {"stream": <stream>, "writes": {">=": 1}}   how many times an output was written
#   {"check": <name>}                  one of CHECKS, for what one field can't say
# A path is keys joined with /, where * matches any key: "Runner */Steal". A want is a value
# (equal), {"in": [...]}, {"not": value}, or {">=": n} / {"<=": n}.


def _values(obj: Any, path: list[str]) -> list[Any]:
    if not path:
        return [obj]
    head, rest = path[0], path[1:]
    out = []
    if isinstance(obj, jsondiff.Obj):
        for k, v in obj:
            if k == head or ("*" in head and fnmatch.fnmatchcase(k, head)):
                out += _values(v, rest)
    elif isinstance(obj, list) and head == "*":
        for item in obj:
            out += _values(item, rest)
    elif isinstance(obj, list) and head.isdigit() and int(head) < len(obj):
        out += _values(obj[int(head)], rest)
    return out


def _holds(value: Any, want: Any) -> bool:
    if isinstance(want, dict):
        if "in" in want:
            return value in want["in"]
        if "not" in want:
            return value != want["not"]
        if ">=" in want:
            return isinstance(value, (int, float)) and value >= want[">="]
        if "<=" in want:
            return isinstance(value, (int, float)) and value <= want["<="]
        raise BullpenError(f"unknown expectation {want}")
    return jsondiff.same_scalar(value, want)


def _matches(obj: Any, conditions: dict) -> bool:
    return all(any(_holds(v, want) for v in _values(obj, path.split("/")))
               for path, want in conditions.items())


def _events(stat) -> list:
    return next((v for k, v in stat if k == "Events"), [])


def _get(obj, key, default=None):
    return next((v for k, v in obj if k == key), default)


def _walk_off(stat) -> bool:
    """The home team won in a bottom half."""
    events = _events(stat)
    return bool(events) and _get(events[-1], "Half Inning") == 1 and \
        _get(stat, "Home Score", 0) > _get(stat, "Away Score", 0)


def _extra_innings(stat) -> bool:
    return _get(stat, "Innings Played", 0) > _get(stat, "Innings Selected", 99)


def _ended_early(stat) -> bool:
    """A mercy: the game ended before its innings were played, without a quit."""
    return _get(stat, "Innings Played", 99) < _get(stat, "Innings Selected", 0) and \
        _get(stat, "Quitter Team") in ("None", None, 255)


CHECKS = {"walk_off": _walk_off, "extra_innings": _extra_innings, "ended_early": _ended_early}


def decoded_stat_file(writes: list[capture.Write]) -> Any:
    """The game's decoded stat file (the quit file's if it only has that)."""
    stats = [w for w in writes if w.group == "stat" and w.name.startswith("decoded.")] or \
            [w for w in writes if w.group == "stat" and w.name.startswith("quit.decode.")]
    if not stats:
        return None
    value, _ = jsondiff.parse(stats[-1].text)
    return value


def check_expectations(game: Game, writes: list[capture.Write]) -> list[str]:
    """What's wrong with a run of the game: a failed expectation means the game no longer makes
    the play it was kept for, so its comparison would test less than it says."""
    stat = decoded_stat_file(writes)
    if stat is None:
        return ["no decoded stat file was written"]
    streams = capture.streams(writes)
    failures = []
    for e in game.expect:
        if "event" in e:
            if not any(_matches(ev, e["event"]) for ev in _events(stat)):
                failures.append(f"no event matches {json.dumps(e['event'])}")
        elif "game" in e:
            if not _matches(stat, e["game"]):
                failures.append(f"the game doesn't match {json.dumps(e['game'])}")
        elif "check" in e:
            if e["check"] not in CHECKS:
                failures.append(f"unknown check {e['check']}")
            elif not CHECKS[e["check"]](stat):
                failures.append(f"check {e['check']} doesn't hold")
        elif "stream" in e:
            n = len(streams.get(e["stream"], []))
            if not _holds(n, e["writes"]):
                failures.append(f"{e['stream']} written {n} time(s), expected {json.dumps(e['writes'])}")
        else:
            failures.append(f"unknown expectation {json.dumps(e)}")
    return failures
