"""Plays at random, at scale: both teams' controllers pitch, swing, run and field whatever a seed
says, from many situations, each play judged by the answer key and by which of the inventory's
testing targets it reaches.

    python -m bullpen.explore --tries 500 [--seed 1] [--steps 1] [--minutes 10] [--out bullpen-explore]

Hits are placed (batting.swing's hit), so plays that a real swing makes once in a thousand pitches
come up as often as any other. Each try is a list of play.py's steps, so it can be kept as a game
(--keep) or made smaller (shrink.py) as it stands. The same seed plays the same tries.
"""

from __future__ import annotations

import argparse
import functools
import json
import random
import re
import shutil
import sys
import tempfile
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import answer_key, capture, games, hud, inventory, jsondiff, msb, play
from .client import BadStatFile, Bullpen, BullpenError
from .fork import Fork, default_workers

BASES = ("FIRST", "SECOND", "THIRD", "HOME")
RUNNERS = ("none", "1", "2", "3", "1,2", "1,3", "2,3", "loaded")


# ---- What to try ----

def random_situation(rng: random.Random) -> dict:
    """hud.boot_hud's arguments: early enough that one play doesn't end the game, most times."""
    late = rng.random() < 0.25
    inning = 3 if late else rng.choice((1, 2))
    half = rng.choice(("top", "bottom"))
    return dict(innings_selected=3, inning=inning, half=half,
                outs=rng.choice((0, 0, 1, 1, 2)), balls=rng.choice((0, 0, 0, 1, 2, 3)),
                strikes=rng.choice((0, 0, 0, 1, 2)), runners=rng.choice(RUNNERS),
                lead=rng.choice((-3, -1, 0, 0) if half == "bottom" else (-3, -1, 0, 1, 3)),
                batter=rng.randrange(9), stars=(rng.randrange(6), rng.randrange(6)),
                stadium=rng.randrange(6), seed=rng.randrange(10 ** 6), home_player="Bullpen 2")


def _hit(rng: random.Random) -> list[int]:
    kind = rng.choice(("ground", "ground", "line", "line", "fly", "fly", "pop"))
    launch = {"ground": (-60, 40), "line": (40, 200), "fly": (200, 560), "pop": (560, 960)}[kind]
    # Fair is 0x200 (first base line) to 0x600; one in six goes a little foul
    direction = rng.randrange(0x200, 0x601)
    if rng.random() < 1 / 6:
        direction = rng.choice((rng.randrange(0x180, 0x200), rng.randrange(0x600, 0x680)))
    return [direction, rng.randrange(*launch), rng.randrange(30, 250)]


def _inputs(rng: random.Random, buttons: tuple, n: int, until: int) -> list[list]:
    """A few button presses, some with the stick pushed one way."""
    out = []
    at = 0
    for _ in range(rng.randrange(1, n + 1)):
        at += rng.randrange(1, max(2, until // n))
        stick = rng.choice((None, [255, 128], [128, 255], [0, 128], [128, 0]))
        out.append([at, [rng.choice(buttons)], stick])
        at += rng.randrange(2, 30)
        out.append([at, []])
        at += 1
    return out


def random_step(rng: random.Random) -> dict:
    """One pitch (or pickoff) with everything about it chosen: play.py's at_bat."""
    step: dict = {"do": "at_bat"}
    if rng.random() < 0.05:
        step["pause"] = True
    roll = rng.random()
    if roll < 0.06:
        step["pickoff"] = rng.choice(BASES[:3])
        step["steal"] = rng.random() < 0.6
        step["field"] = {"inputs": _inputs(rng, ("A", "B"), 5, 200)}
        step["run"] = _inputs(rng, ("X", "Y"), 3, 150)
        return step
    step["pitch"] = rng.choice(("curve", "curve", "change-up", "slider", "perfect", "over-charged", "star",
                                "charged star"))
    if rng.random() < 0.4:
        step["curve"] = rng.choice(("left", "right"))
    if rng.random() < 0.2:
        step["steal"] = True
    if rng.random() < 0.03:
        step["swap"] = rng.choice(("UP", "LEFT", "RIGHT"))
    if roll < 0.18:   # taken, sometimes with the two crowding each other
        if rng.random() < 0.5:
            step["before"] = {"pitcher": [[rng.choice(("LEFT", "RIGHT"))], rng.randrange(10, 60)],
                              "batter": [[rng.choice(("LEFT", "RIGHT"))], rng.randrange(10, 60)]}
        return step
    if roll < 0.28:
        step["bunt"] = {"aim": rng.choice((None, 40, 100, 160)), "pull_back": rng.random() < 0.15}
    else:
        kind = "charge" if rng.random() < 0.3 else "slap"
        step["swing"] = {"kind": kind, "contact_frame": rng.randrange(3, 10),
                         "direction": rng.choice(("none", "pull", "push")),
                         "aim": rng.choice((None, 20, 60, 100, 140, 180)), "star": rng.random() < 0.15}
        if rng.random() < 0.85:
            step["swing"]["hit"] = _hit(rng)
            if rng.random() < 0.7:   # squarely, so that it usually connects
                step["swing"]["aim"] = 100
    step["bobble"] = rng.random() < 0.15
    if rng.random() < 0.6:
        step["field"] = {"throw_to": rng.choice(BASES + (None,)), "wall_jump": rng.random() < 0.3}
        if rng.random() < 0.1:
            step["field"]["hold"] = "runner 0 first"
        if rng.random() < 0.08:   # thrown away: over either line, or out over an outfielder
            step["field"]["wild"] = rng.choice(([1.2, 0.5, -0.2], [-1.2, 0.5, -0.2], [0.3, 0.8, 1.6]))
    else:
        step["field"] = {"inputs": _inputs(rng, ("A", "A", "B", "R", "L"), 6, 260) if rng.random() < 0.8 else []}
    if rng.random() < 0.5:
        step["run"] = _inputs(rng, ("Y", "Y", "X"), 4, 260)
    return step


# ---- Trying it ----

@dataclass
class Try:
    situation: dict
    plan: list[dict]
    targets: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    """Rule and message of everything the answer key finds wrong."""
    results: list[str] = field(default_factory=list)
    error: str | None = None
    seconds: float = 0.0


def _log_size(pen: Bullpen) -> int:
    path = Path(pen.log_dir) / "emulator_stdout.log" if pen.log_dir else None
    return path.stat().st_size if path and path.exists() else 0


def judge(pen: Bullpen, folder: Path, log_from: int = 0) -> tuple[list[str], list[str], list[str]]:
    """(targets reached, answer key problems, results) of the game so far, or of the whole game if
    it's over. log_from: where this play starts in the emulator's log."""
    writes = capture.load(folder)
    if play.game_over(pen):
        play.finish_game(pen)
        pen.run(frames=60)
        writes = capture.load(folder)
        stat = json.loads(next(w.text for w in reversed(writes) if w.stream.startswith("stat/decoded")))
        problems = answer_key.check(stat, answer_key.read_game_log(pen))
    else:
        stat = pen.stats()
        problems = answer_key.check(stat)
    # The detectors read a stat file as jsondiff does, repeated keys and all
    parsed = jsondiff.parse(json.dumps(stat))[0]
    huds = [jsondiff.parse(w.text)[0] for w in writes if w.stream == "hud/decoded.hud.json"]
    log = ""
    if pen.log_dir:
        with open(Path(pen.log_dir) / "emulator_stdout.log", "rb") as f:
            f.seek(log_from)
            log = f.read().decode("utf-8", "replace")
    targets = [i["id"] for i in _targets() if inventory.reached(i, parsed, huds, log, writes)]
    results = [e["Result of AB"] for e in stat["Events"]]
    # A box score that's off goes with the plays that are
    plays = {n: _play(stat, n) for n in sorted({_event(p) for p in problems if p.event is not None})}
    said = [f"{p.rule}: {p.message} | " + ("; ".join(plays.values()) if p.event is None else plays[_event(p)])
            for p in problems]
    return targets, said, results


def _event(problem: answer_key.Problem) -> int:
    """The event a problem is about: where one event doesn't follow from the last, the last one."""
    before = re.search(r"\bevent (\d+) (?:started|left)\b", problem.message)
    return int(before[1]) if before else problem.event


def _play(stat: dict, number: int) -> str:
    """What sort of play an event was, so that failures that only share a rule stay apart."""
    e = next((e for e in stat["Events"] if e["Event Num"] == number), None)
    if e is None:
        return "?"
    before = next((b["Result of AB"] for b in stat["Events"] if b["Event Num"] == number - 1), "None")
    pickoff = f"pickoff after {before}" if before.startswith(("Walk", "Strikeout")) else "pickoff"
    steal = any(e.get(r, {}).get("Steal", "None") != "None" for r in ("Runner 1B", "Runner 2B", "Runner 3B"))
    return (pickoff if "Pitch" not in e else e["Result of AB"]) + (", stealing" if steal else "") + (
        ", ball dead" if e.get("Dead Ball Reason") == "Ball Dead" else "")


@functools.cache
def _targets() -> list[dict]:
    return [i for i in inventory.load() if i["class"] == "target"]


def attempt(pen: Bullpen, situation: dict, plan: list[dict]) -> Try:
    """Play a plan from where pen is and judge it."""
    t = Try(situation, plan)
    started = time.time()
    folder = Path(tempfile.mkdtemp(prefix="bullpen-try-"))
    log_from = _log_size(pen)
    try:
        pen.start_capture(folder)
        try:
            for step in plan:
                if play.game_over(pen):
                    break
                play.play_step(pen, step)
        except BullpenError as err:   # a step the moment didn't allow; what came before still counts
            t.error = str(err).splitlines()[0]
        ready = msb.wait_for_pitch_ready(pen, max_frames=600 if t.error else 4000)["matched"]
        if ready or play.game_over(pen):
            t.targets, t.problems, t.results = judge(pen, folder, log_from)
        else:   # a play that never ends has no event to judge
            t.error = t.error or "the play never ended"
    except BadStatFile as err:
        t.problems = [f"json: {err} | "]
    except (BullpenError, StopIteration) as err:
        t.error = f"{t.error or ''} / {err}".strip(" /").splitlines()[0]
    finally:
        try:
            pen.start_capture(None)
        except BullpenError:
            pass
        shutil.rmtree(folder, ignore_errors=True)
    t.seconds = round(time.time() - started, 2)
    return t


def explore(tries: int, seed: int = 1, steps: int = 1, *, per_situation: int = 48, workers: int | None = None,
            binary: Path | None = None, minutes: float | None = None, report=None) -> list[Try]:
    """Play `tries` random tries, `per_situation` from each random situation."""
    out: list[Try] = []
    deadline = time.time() + minutes * 60 if minutes else None
    n = 0
    while len(out) < tries and (deadline is None or time.time() < deadline):
        rng = random.Random(f"{seed}/{n}")
        n += 1
        situation = random_situation(rng)
        plans = [[random_step(rng) for _ in range(steps)]
                 for _ in range(min(per_situation, tries - len(out)))]
        out += _from(situation, plans, workers, binary, report)
    return out


def _from(situation: dict, plans: list[list[dict]], workers: int | None, binary: Path | None, report) -> list[Try]:
    """Every plan, each from the same start of the same situation."""
    workers = min(workers or default_workers(), len(plans))
    with tempfile.TemporaryDirectory(prefix="bullpen-explore-") as tmp:
        path = hud.boot_hud(Path(tmp), **situation)
        with Fork(path, workers=workers, binary=binary, log_dir=Path(tmp), no_replays=True) as fork:
            done = fork.map(lambda pen, plan: attempt(pen, situation, plan), plans)
    tries = [t if isinstance(t, Try) else Try(situation, plan, error=str(t)) for t, plan in zip(done, plans)]
    if report:
        for t in tries:
            report(t)
    return tries


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tries", type=int, default=200)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--steps", type=int, default=1, help="pitches in each try")
    ap.add_argument("--per-situation", type=int, default=48)
    ap.add_argument("--minutes", type=float, help="stop starting new situations after this long")
    ap.add_argument("--aimed", action="append", nargs="?", const="", metavar="NAME",
                    help="aimed.py's plays instead of random ones, all of them or those named")
    ap.add_argument("--workers", type=int, default=default_workers())
    ap.add_argument("--binary", type=Path)
    ap.add_argument("--out", type=Path, default=Path("bullpen-explore"))
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    started = time.time()
    with open(a.out / f"tries-{'aimed' if a.aimed else a.seed}.jsonl", "w", encoding="utf-8") as log:
        def report(t: Try) -> None:
            log.write(json.dumps(asdict(t)) + "\n")
            log.flush()
            for p in t.problems:
                print(f"WRONG {p}\n      {json.dumps(t.plan)}", flush=True)
        if a.aimed:
            from .aimed import aimed
            done = [t for name, situation, plans in aimed() if any(n in name for n in a.aimed)
                    for t in _from(situation, plans, a.workers, a.binary, report)]
        else:
            done = explore(a.tries, a.seed, a.steps, per_situation=a.per_situation, workers=a.workers,
                           binary=a.binary, minutes=a.minutes, report=report)
    wrong = [t for t in done if t.problems]
    reached = {x for t in done for x in t.targets}
    print(f"{len(done)} tries in {time.time() - started:.0f} s: {len(wrong)} wrong by the answer key, "
          f"{sum(1 for t in done if t.error)} cut short, {len(reached)} testing targets reached")
    print("results:", dict(Counter(r for t in done for r in t.results).most_common()))
    print("cut short:", dict(Counter(t.error for t in done if t.error).most_common(12)))
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
