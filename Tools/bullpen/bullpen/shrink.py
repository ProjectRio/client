"""Makes the plays explore.py found wrong as small as they go, and keeps each as a game.

    python -m bullpen.shrink bullpen-explore/tries-1.jsonl [--games <folder>] [--only score]

Failures are grouped by what the answer key said, numbers and names aside, and one of each kind is
made smaller: a step, an input or a setting is taken out for as long as the same thing still goes
wrong. The game it saves (game.json and hud.json, laid out as in games/) plays from a fresh boot.
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Iterator

from . import games, hud
from .client import BullpenError
from .explore import Try, attempt
from .fork import Fork, default_workers

# The plainest setting for each part of a situation, tried in this order. The last inning comes
# first: it makes the kept game short.
PLAIN = [("half", "top"), ("inning", 3), ("lead", 0), ("seed", None), ("stadium", 0), ("stars", (0, 0)),
         ("balls", 0), ("strikes", 0), ("batter", 3), ("outs", 2), ("outs", 0), ("runners", "none"),
         ("runners", "1"), ("runners", "2"), ("runners", "3")]


def kind(problem: str) -> str:
    """What sort of failure this is: the rule and its message without numbers, names or bases."""
    rule, _, message = problem.partition(": ")
    message = re.sub(r"\([^)]*\)|\d+|'[^']*'", "#", message)
    return f"{rule}: {message}"


def smaller_steps(plan: list[dict]) -> Iterator[list[dict]]:
    """Plans with one thing less, biggest cuts first."""
    for i in range(len(plan)):
        if len(plan) > 1:
            yield plan[:i] + plan[i + 1:]

    def changed(i: int, step: dict) -> list[dict]:
        return plan[:i] + [step] + plan[i + 1:]

    for i, step in enumerate(plan):
        for key in ("run", "bobble", "steal", "curve", "before", "steal_stick"):
            if step.get(key):
                yield changed(i, {k: v for k, v in step.items() if k != key})
            elif key in step:   # false, or nothing in it
                yield changed(i, {k: v for k, v in step.items() if k != key})
        if step.get("field") not in (None, {"inputs": []}):
            yield changed(i, {**step, "field": {"inputs": []}})
        if step.get("pitch", "curve") != "curve":
            yield changed(i, {**step, "pitch": "curve"})
        for part in ("swing", "bunt"):
            if part in step:
                yield changed(i, {k: v for k, v in step.items() if k != part})
        plain = {"kind": "slap", "contact_frame": 6, "direction": "none", "aim": None, "star": False,
                 "pull_back": False}
        for part in ("swing", "bunt"):
            for key, value in step.get(part, {}).items():
                if key in plain and value != plain[key]:
                    yield changed(i, {**step, part: {**step[part], key: plain[key]}})
        for where in ("run", "field"):
            inputs = step.get("run") if where == "run" else (step.get("field") or {}).get("inputs")
            for j in range(0, len(inputs or []), 2):   # a press and its letting go
                fewer = inputs[:j] + inputs[j + 2:]
                yield changed(i, {**step, "run": fewer} if where == "run" else {**step, "field": {"inputs": fewer}})


def _wrong_same_way(t, want: str) -> bool:
    return isinstance(t, Try) and any(kind(p) == want for p in t.problems)


def _shrink_plan(situation: dict, plan: list[dict], want: str, binary, workers) -> list[dict]:
    with tempfile.TemporaryDirectory(prefix="bullpen-shrink-") as tmp:
        path = hud.boot_hud(Path(tmp), **situation)
        with Fork(path, workers=workers, binary=binary, no_replays=True) as fork:
            while True:
                candidates = list(smaller_steps(plan))
                done = fork.map(lambda pen, p: attempt(pen, situation, p), candidates,
                                stop=lambda t: _wrong_same_way(t, want))
                plan_next = next((c for c, t in zip(candidates, done) if _wrong_same_way(t, want)), None)
                if plan_next is None:
                    return plan
                plan = plan_next


def _try_fresh(situation: dict, plan: list[dict], binary) -> Try | None:
    with tempfile.TemporaryDirectory(prefix="bullpen-shrink-") as tmp:
        try:
            path = hud.boot_hud(Path(tmp), **situation)
            with Fork(path, workers=1, binary=binary, no_replays=True) as fork:
                return attempt(fork.pens[0], situation, copy.deepcopy(plan))
        except BullpenError:
            return None


def _shrink_situation(situation: dict, plan: list[dict], want: str, binary, workers) -> dict:
    # Each setting on its own, all at once; then the ones that worked, one on top of another
    options = [(k, v) for k, v in PLAIN if situation.get(k) != v]
    with ThreadPoolExecutor(workers) as pool:
        ok = list(pool.map(lambda kv: _wrong_same_way(_try_fresh({**situation, kv[0]: kv[1]}, plan, binary), want),
                           options))
    settled: set[str] = set()
    for (k, v), works in zip(options, ok):
        if not works or k in settled:
            continue
        now = {**situation, k: v}
        if now == situation:
            continue
        if _wrong_same_way(_try_fresh(now, plan, binary), want):
            situation = now
            settled.add(k)
    return situation


def shrink(situation: dict, plan: list[dict], want: str, *, binary: Path | None = None,
           workers: int | None = None) -> tuple[dict, list[dict]]:
    workers = workers or default_workers()
    plan = _shrink_plan(situation, plan, want, binary, workers)
    situation = _shrink_situation(situation, plan, want, binary, workers)
    return situation, _shrink_plan(situation, plan, want, binary, workers)


def keep(name: str, about: str, situation: dict, plan: list[dict], folder: Path, *,
         expect: list[dict] | None = None, categories: list[str] | None = None,
         made_by: dict | None = None, known: list[dict] | None = None) -> games.Game:
    """Save a try as a game."""
    game = games.Game(name, about, plan, {"no_replays": True}, expect or [], categories or [],
                      {**(made_by or {}), "situation": situation}, known or [])
    game.save(folder)
    with tempfile.TemporaryDirectory() as tmp:
        path = hud.boot_hud(Path(tmp), **situation)
        (game.folder / "hud.json").write_bytes(path.read_bytes())
    return game


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tries", type=Path, nargs="+", help="tries-*.jsonl files from explore.py")
    ap.add_argument("--games", type=Path, default=Path("bullpen-found"), help="where to keep the games")
    ap.add_argument("--only", help="failures whose text has this in it")
    ap.add_argument("--list", action="store_true", help="only list the kinds of failure")
    ap.add_argument("--binary", type=Path)
    ap.add_argument("--workers", type=int, default=default_workers())
    a = ap.parse_args(argv)
    found: dict[str, list[dict]] = {}
    for path in a.tries:
        for line in path.read_text(encoding="utf-8").splitlines():
            t = json.loads(line)
            for k in {kind(p) for p in t["problems"]}:
                if not a.only or a.only in k:
                    found.setdefault(k, []).append(t)
    for k, ts in sorted(found.items(), key=lambda kv: -len(kv[1])):
        print(f"{len(ts):4} x {k}")
    if a.list:
        return 0
    for n, (k, ts) in enumerate(sorted(found.items(), key=lambda kv: -len(kv[1])), start=1):
        started = time.time()
        t = min(ts, key=lambda t: len(json.dumps(t["plan"])))
        situation, plan = shrink(t["situation"], t["plan"], k, binary=a.binary, workers=a.workers)
        name = f"found_{n:02}_{re.sub(r'[^a-z]+', '_', k.split(':')[0].lower()).strip('_')}"
        keep(name, f"Found by explore.py. The answer key said: {k}", situation, plan, a.games,
             made_by={"found": k, "times": len(ts)}, known=[{"rule": k.split(": ")[0], "about": k}])
        print(f"\n{name} ({time.time() - started:.0f} s): {k}\n  {json.dumps(situation)}\n  {json.dumps(plan)}",
              flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
