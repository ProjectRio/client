"""The fixed games the stat tracker's output is compared on, kept in Tools/bullpen/games.

Each game is a folder:
  hud.json    the HUD it boots from
  game.json   {"about": what it's for,
               "plan": the steps for each pitch (see play.py), then the game is played out,
               "pen": options for the emulator, e.g. {"no_replays": true}, or {"netplay": true}
                      to play it over netplay between two of them (netplay.py),
               "expect": what the decoded stat file must show, so the game still tests what
                         it's for (see check_expectations),
               "categories": what kind of game it is, from CATEGORIES, e.g. ["baserunning"];
                         compare --category picks games by these,
               "made_by": how it was made (scenarios.py),
               "known": what's already known to be wrong in this game, one entry for each rule it
                        breaks: {"rule": the answer key's rule, or "web" for its upload,
                                 "about": the bug}. The tests pass while it's still wrong in
                        that way, and say so once it isn't (see known_problems)}

The same HUD and plan replay the same game on any build whose game code hasn't changed, so
nothing is searched for when the games are run: scenarios.py found the plans once.
"""

from __future__ import annotations

import fnmatch
import json
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import answer_key, capture, jsondiff, play
from .netplay import NetPlay
from .client import Bullpen, BullpenError

# What kind of game each is, so a run can take only the games a change touches. The testing
# inventory's items use the same names (and "roster" for characters, stadiums and logos).
CATEGORIES = ("at-bat", "baserunning", "fielding", "game-flow", "pause", "hud", "web", "roster")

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
    known: list[dict] = field(default_factory=list)
    folder: Path | None = None

    @property
    def hud(self) -> Path:
        return Path(self.folder) / "hud.json"

    def save(self, games_dir: Path = GAMES_DIR) -> Path:
        folder = Path(games_dir) / self.name
        folder.mkdir(parents=True, exist_ok=True)
        data = {"about": self.about, "plan": self.plan, "pen": self.pen, "expect": self.expect,
                "categories": self.categories, "made_by": self.made_by}
        if self.known:
            data["known"] = self.known
        (folder / "game.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        self.folder = folder
        return folder


def load(folder: Path) -> Game:
    folder = Path(folder)
    data = json.loads((folder / "game.json").read_text(encoding="utf-8"))
    # Without a HUD the game boots to the main menu, for plans that start there
    if not (folder / "hud.json").exists() and data["plan"][0]["do"] not in ("menu_game", "mode"):
        raise BullpenError(f"{folder.name} has no hud.json")
    return Game(name=folder.name, about=data.get("about", ""), plan=data.get("plan", []),
                pen=data.get("pen", {}), expect=data.get("expect", []), categories=data.get("categories", []),
                made_by=data.get("made_by", {}), known=data.get("known", []), folder=folder)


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

    def log(self) -> str:
        """What the emulator printed."""
        path = self.capture_dir.parent / "emulator_stdout.log"
        return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""


def record(game: Game, binary: Path, out_dir: Path, label: str, recording: Path | None = None) -> Run:
    """Play the game from a fresh boot on one build, capturing everything the tracker writes, into
    out_dir/<label>/ (capture/, user/ and the emulator's logs). With recording, also record what the
    stat tracker reads there, for replay.py."""
    run_dir = Path(out_dir) / label
    shutil.rmtree(run_dir, ignore_errors=True)
    run = Run(game.name, label, run_dir / "capture", run_dir / "user")
    start = time.time()
    try:
        options = dict(game.pen)
        netplay = options.pop("netplay", False)
        hud = str(game.hud) if game.hud.exists() else None
        if (game.folder / "codes.txt").exists():
            options["codes"] = game.folder / "codes.txt"
        if netplay:
            if recording is not None:
                raise BullpenError("a netplay game can't be recorded")
            pen = NetPlay(hud=hud, log_dir=run_dir, user_dir=run.user_dir, capture=run_dir / "captures",
                          binary=Path(binary), paused=False, **options)
        else:
            pen = Bullpen(hud=hud, log_dir=run_dir, user_dir=run.user_dir, capture=run.capture_dir,
                          binary=Path(binary), **options)
        paused, pen.paused = pen.paused, pen.paused or recording is not None
        with pen:
            if recording is not None:   # from the first frame, before the tracker sees the game
                pen.start_recording(recording)
                if not paused:
                    pen.call("resume")
            play.play_plan(pen, game.plan)
            if not play.ends_early(game.plan):
                play.finish_game(pen)
            # The stat file is the last thing written; give the encoded file and the
            # populate_db payload, a frame or so later, time to land
            pen.run(frames=60)
            if recording is not None:
                pen.stop_recording()
            if play.left_game(pen) or play.ends_early(game.plan):
                pass    # the game's own log goes with the game
            else:
                (run_dir / "game_log.json").write_text(json.dumps(answer_key.read_game_log(pen), indent=1))
    except BullpenError as e:
        run.error = str(e).splitlines()[0]
    # The memory card: 16 MB a game, and nothing reads it
    for card in (run.user_dir / "GC", *run.user_dir.glob("*/GC")):
        shutil.rmtree(card, ignore_errors=True)
    if game.pen.get("netplay") and (run_dir / "captures").exists():
        run.error = run.error or _netplay_files(run, run_dir, game.plan)
    run.seconds = round(time.time() - start, 1)
    if run.error is None:
        run.disk_problems = capture.check_against_disk(run.writes(), run.user_dir)
    return run


def _netplay_files(run: Run, run_dir: Path, plan: list[dict]) -> str | None:
    """Put the host's files where a game's are, and say if the guest's stat files differ from them."""
    captures = [run_dir / "captures" / who for who in ("host", "guest")]
    # All but the time each side's clock had
    stats = [[re.sub(r'"Date - (Start|End)": "[^"]*"', "", w.text) for w in capture.load(c) if w.group == "stat"]
             for c in captures]
    captures[0].rename(run.capture_dir)
    shutil.copy(run_dir / "host" / "emulator_stdout.log", run_dir / "emulator_stdout.log")
    run.user_dir = run.user_dir / "host"
    if not any(step.get("do") == "desync" for step in plan) and stats[0] != stats[1]:
        return "the host and the guest wrote different stat files"
    return None


def known_problems(game: Game, problems: list[tuple[str, str]], web: bool = False) -> tuple[list[str], list[str]]:
    """Sorts a run's problems, each (rule, message), into the new ones and the known bugs they show.
    A known bug that no longer shows is a new problem too: its entry has to go."""
    known = {k["rule"]: k["about"] for k in game.known if (k["rule"] == "web") == web}
    broken = {rule for rule, _ in problems}
    new = [f"[{rule}] {message}" for rule, message in problems if rule not in known]
    new += [f"known bug no longer seen ({rule}), so take it out of game.json: {about}"
            for rule, about in known.items() if rule not in broken]
    return new, sorted({about for rule, about in known.items() if rule in broken})


def wrong_events(game: Game, writes: list[capture.Write]) -> list[tuple[str, str]]:
    """The known bugs with an "event", what the stat file should say, that it doesn't say: for a play
    recorded wrong in a way no rule of the answer key sees."""
    known = [k for k in game.known if k["rule"] == "event"]
    events = _events(decoded_stat_file(writes)) if known else []
    return [("event", f"no event matches {json.dumps(k['event'])}") for k in known
            if not any(_matches(e, k["event"]) for e in events)]


def explained(problem: str, kept: list[Game]) -> str | None:
    """The known bug a failure in random play (explore.py) comes from, by the "random" pattern of a
    kept game that shows the bug. Once the bug is fixed and its entry goes, the failure counts again."""
    return next((k["about"] for g in kept for k in g.known
                 if "random" in k and re.search(k["random"], problem)), None)


# ---- Expectations ----
#
# Each is one of
#   {"event": {<path>: <want>, ...}}   some event in the decoded stat file matches every path
#   {"game": {<path>: <want>, ...}}    the decoded stat file's top level matches
#   {"stream": <stream>, "writes": {">=": 1}}   how many times an output was written
#   {"check": <name>}                  one of CHECKS, for what one field can't say
#   {"target": <id>}                   the run reaches this item of the testing inventory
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


_NOT_A_NUMBER = re.compile(r'(?<=": )-?(?:nan|inf)(?:\(\w+\))?(?=[,\s])')


def decoded_stat_file(writes: list[capture.Write]) -> Any:
    """The game's decoded stat file (the quit or crash file's if it only has that)."""
    for prefix in ("decoded.", "quit.decode.", "crash.decode."):
        stats = [w for w in writes if w.group == "stat" and w.name.startswith(prefix)]
        if stats:
            # A file with nan in it isn't JSON, which the answer key reports, but the play can still be checked
            text = stats[-1].text
            stat, error = jsondiff.parse(text)
            return jsondiff.parse(_NOT_A_NUMBER.sub("null", text))[0] if error else stat
    return None


def check_expectations(game: Game, writes: list[capture.Write], log: str | None = None) -> list[str]:
    """What's wrong with a run of the game: a failed expectation means the game no longer makes
    the play it was kept for, so its comparison would test less than it says. Without the emulator's
    log, the targets only it shows are passed over."""
    stat = decoded_stat_file(writes)
    if stat is None and any("stream" not in e for e in game.expect):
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
        elif "target" in e:
            from . import inventory  # inventory imports this module in its detectors
            item = next((i for i in inventory.load() if i["id"] == e["target"]), None)
            huds = [jsondiff.parse(w.text)[0] for w in writes if w.stream == "hud/decoded.hud.json"]
            if item is None:
                failures.append(f"no testing target {e['target']}")
            elif log is None and '"log"' in json.dumps(item["detector"]):
                continue
            elif not inventory.reached(item, stat, huds, log or "", writes):
                failures.append(f"no longer reaches {e['target']} ({item['about']})")
        else:
            failures.append(f"unknown expectation {json.dumps(e)}")
    return failures
