"""Picks, from everything explore.py played, the few plays that reach the most testing targets no
kept game reaches yet, and keeps each as a game.

    python -m bullpen.cover bullpen-explore/tries-*.jsonl [--games <folder>] [--compare <compare --out folder>]

A kept game has to end, so a play moves to the last inning with the side that isn't batting far
enough ahead (or tied, for a play that ends the game itself). Whatever that changes, the game is
kept only if it still reaches the targets it was picked for and the answer key finds nothing wrong.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import answer_key, coverage, games, hud, inventory
from .client import BullpenError, _default_binary
from .explore import Try
from .fork import default_workers

# A target's kind says what the game is about
CATEGORY = {"Out": "baserunning", "Steal": "baserunning", "Bobble": "fielding", "Action": "fielding",
            "Position": "fielding", "ManualSelect": "fielding", "path.game": "game-flow", "path.hud": "hud"}


def pick(tries: list[Try], reached: set[str], most: int = 60) -> list[tuple[Try, set[str]]]:
    """Plays by how many targets each adds, until none adds any."""
    # Targets every game reaches by being played to its end don't count toward picking one
    left = [(t, set(t.targets) - reached) for t in tries if not t.problems and not t.error]
    out = []
    while left and len(out) < most:
        best, new = max(left, key=lambda tn: (len(tn[1]), -len(json.dumps(tn[0].plan))))
        if not new:
            break
        out.append((best, new))
        reached = reached | new
        left = [(t, n - new) for t, n in left if n - new]
    return out


def ending(situation: dict) -> list[dict]:
    """The same moment in a last inning that ends soon, likeliest first."""
    top = situation["half"] == "top"
    last = {**situation, "innings_selected": 3, "inning": 3}
    return [{**last, "lead": 6 if top else -6}, {**last, "lead": 3 if top else -3}, situation]


def name_for(new: set[str], taken: set[str]) -> str:
    """A name from the rarest-sounding target: a value before a code path."""
    first = sorted(new, key=lambda i: (i.startswith("path."), "Position" in i or "Contact." in i, i))[0]
    parts = first.split(".")
    words = parts[2:]
    base = re.sub(r"[^a-z0-9]+", "_", "_".join(words).lower()).strip("_")
    name, n = base, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    return name


def keep(t: Try, new: set[str], name: str, binary: Path, folder: Path) -> tuple[games.Game | None, set[str], str]:
    """(the game, the targets it reaches, why not) trying each ending."""
    items = {i["id"]: i for i in inventory.load()}
    why = ""
    for situation in ending(t.situation):
        with tempfile.TemporaryDirectory(prefix=f"bullpen-cover-{name}-") as tmp:
            try:
                path = hud.boot_hud(Path(tmp) / "hud", **situation)
                game = games.Game(name, "", t.plan, {"no_replays": True}, [], [], {"situation": situation})
                game.save(Path(tmp) / "g")
                (game.folder / "hud.json").write_bytes(path.read_bytes())
                run = games.record(game, binary, Path(tmp) / "run" / name, "check")
            except BullpenError as err:
                why = str(err)
                continue
            if run.error:
                why = run.error
                continue
            wrong = answer_key.check_run(Path(tmp) / "run" / name / "check")
            if wrong:
                why = f"the answer key: {wrong[0]}"
                continue
            got = set(coverage.collect(Path(tmp) / "run")["inventory"])
            if not new <= got:
                why = "lost " + ", ".join(sorted(new - got))
                continue
            ids = sorted(new, key=lambda i: (i.startswith("path."), i))
            game.about = "; ".join(items[i]["about"] for i in ids[:4]) + (f"; {len(ids) - 4} more" if len(ids) > 4 else "")
            game.expect = [{"target": i} for i in ids]
            game.categories = sorted({c for i in ids for c in items[i]["categories"] if c in games.CATEGORIES})
            game.save(folder)
            (Path(folder) / name / "hud.json").write_bytes(path.read_bytes())
            return game, got, ""
    return None, set(), why


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tries", type=Path, nargs="+")
    ap.add_argument("--games", type=Path, default=games.GAMES_DIR)
    ap.add_argument("--compare", type=Path, action="append", default=[], help="runs of the kept games, for what they already reach")
    ap.add_argument("--most", type=int, default=60)
    ap.add_argument("--jobs", type=int, default=default_workers())
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    tries = [Try(**json.loads(line)) for p in a.tries for line in p.read_text(encoding="utf-8").splitlines()]
    reached: set[str] = set()
    for run in a.compare:
        reached |= set(coverage.collect(run)["inventory"])
    print(f"{len(tries)} tries; the kept games reach {len(reached)} targets", flush=True)
    failed_tries: list = []
    binary = _default_binary()
    taken = {p.name for p in Path(a.games).glob("*")} if Path(a.games).exists() else set()
    while True:
        picked = pick([t for t in tries if t not in failed_tries], reached, a.most)
        if not picked:
            break
        if a.dry_run:
            for t, new in picked:
                print(f"  +{len(new):3} {name_for(new, taken)}: {', '.join(sorted(new))}")
            return 0
        jobs = []
        for t, new in picked[:a.jobs * 2]:
            name = name_for(new, taken)
            taken.add(name)
            jobs.append((t, new, name))
        with ThreadPoolExecutor(a.jobs) as pool:
            done = list(pool.map(lambda j: keep(j[0], j[1], j[2], binary, a.games), jobs))
        for (t, new, name), (game, got, why) in zip(jobs, done):
            if game is None:
                failed_tries.append(t)
                taken.discard(name)
                print(f"  not kept, {name}: {why}", flush=True)
            else:
                reached |= got
                print(f"  {name}: {game.about}", flush=True)
    total = [i["id"] for i in inventory.load() if i["class"] == "target"]
    print(f"{len(reached & set(total))} of {len(total)} targets reached")
    return 0


if __name__ == "__main__":
    sys.exit(main())
