"""What the kept games cover, from a compare run: how many of the testing inventory's targets
(inventory.json) some game reaches, and the ones none does, each with how a game would get it
(search or record); the values each coded stat file field takes; and the kinds of game played.
The targets no game reaches are the to-do list for new scenarios (scenarios.py) and recordings.

    python -m bullpen.coverage <compare --out folder> [--label base]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import capture, games, inventory, jsondiff

# Decoded stat file fields whose values are listed, as lists of keys ("*" matching any key: each
# event, runner or fielder). Which values they should take is the inventory's job: it reads them
# from the tracker, so this is only what the games did.
FIELDS: list[list[str]] = [
    ["Events", "*", "Result of AB"],
    ["Events", "*", "Dead Ball Reason"],
    ["Events", "*", "Runner *", "Out Type"],
    ["Events", "*", "Runner *", "Steal"],
    ["Events", "*", "Pitch", "Pitch Type"],
    ["Events", "*", "Pitch", "Charge Type"],
    ["Events", "*", "Pitch", "Type of Swing"],
    ["Events", "*", "Pitch", "Contact", "Type of Contact"],
    ["Events", "*", "Pitch", "Contact", "Star Swing Five-Star"],
    ["Events", "*", "Pitch", "Contact", "Input Direction - Push/Pull"],
    ["Events", "*", "Pitch", "Contact", "Contact Result - Primary"],
    ["Events", "*", "Pitch", "Contact", "Contact Result - Secondary"],
    ["Events", "*", "Pitch", "Contact", "* Fielder", "Fielder Action"],
    ["Events", "*", "Pitch", "Contact", "* Fielder", "Fielder Bobble"],
    ["Events", "*", "Pitch", "Contact", "* Fielder", "Fielder Manual Selected"],
    ["StadiumID"], ["Innings Selected"], ["Netplay"], ["Quitter Team"], ["TagSetID"],
    ["Events", "*", "Pitch", "Star Pitch"], ["Events", "*", "Star Chance"],
    ["Events", "*", "Num Outs During Play"],
    ["Events", "*", "Pitch", "Contact", "* Fielder", "Fielder Jump"],
    ["Events", "*", "Pitch", "Contact", "* Fielder", "Fielder Swap"],
]


def _name(path: list[str]) -> str:
    return " > ".join(path)


def collect(run_dir: Path, label: str | None = None) -> dict:
    """{path: {value: [games]}} over the decoded stat files of a compare run, plus game kinds."""
    run_dir = Path(run_dir)
    seen: dict[str, dict[str, list[str]]] = {_name(p): {} for p in FIELDS}
    kinds: dict[str, list[str]] = {}
    played = []
    items = inventory.load()
    reached: dict[str, list[str]] = {}
    for game_dir in sorted(p for p in run_dir.iterdir() if p.is_dir()):
        labels = sorted(p.name for p in game_dir.iterdir() if (p / "capture").is_dir())
        if not labels:
            continue
        use = label if label in labels else labels[0]
        writes = capture.load(game_dir / use / "capture")
        stat = games.decoded_stat_file(writes)
        if stat is None:    # a run that wrote no stat file still counts for what its log shows
            stat = jsondiff.parse("{}")[0]
        played.append(game_dir.name)
        for path in FIELDS:
            for v in games._values(stat, path):
                if not isinstance(v, (jsondiff.Obj, list)):
                    seen[_name(path)].setdefault(str(v), []).append(game_dir.name)
        for name, check in games.CHECKS.items():
            if check(stat):
                kinds.setdefault(name, []).append(game_dir.name)
        for stream in capture.streams(writes):
            kinds.setdefault(f"writes {stream}", []).append(game_dir.name)
        huds = [jsondiff.parse(w.text)[0] for w in writes if w.stream == "hud/decoded.hud.json"]
        log_path = game_dir / use / "emulator_stdout.log"
        log = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
        for item in items:
            if inventory.reached(item, stat, huds, log, writes):
                reached.setdefault(item["id"], []).append(game_dir.name)
    return {"games": played, "seen": seen, "kinds": kinds, "inventory": reached}


def _reach(item: dict) -> str:
    return "gap" if item.get("gap") else (item.get("reach") or "search")


def missing_by_reach(reached: dict[str, list[str]], items: list[dict] | None = None) -> dict[str, list[str]]:
    """The ids of the targets no game reaches, by how a game would get them: "search" (a
    scripted game), "record" (a person plays it) or "gap" (a known gap, such as quits)."""
    items = inventory.load() if items is None else items
    out: dict[str, list[str]] = {"search": [], "record": [], "gap": []}
    for i in items:
        if i["class"] == "target" and i["id"] not in reached:
            out[_reach(i)].append(i["id"])
    return out


def inventory_report(reached: dict[str, list[str]], items: list[dict] | None = None) -> tuple[list[str], dict]:
    """Lines on the inventory's targets: how many some game reaches, and the rest by table, each
    marked with how a game would get it. Also returns the missing abouts by table."""
    items = inventory.load() if items is None else items
    targets = [i for i in items if i["class"] == "target"]
    missing: dict[str, list[str]] = {}
    by_reach = missing_by_reach(reached, items)
    no_detector = 0
    for i in targets:
        if i["id"] in reached:
            continue
        if not i.get("detector"):
            no_detector += 1
        missing.setdefault(inventory.group_of(i), []).append(i["about"])
    hit = sum(1 for i in targets if i["id"] in reached)
    lines = [f"\nInventory: {hit} of {len(targets)} targets reached"
             + (f" ({no_detector} of the rest have no detector yet)" if no_detector else ""),
             f"  missing by how a game would get them: {len(by_reach['search'])} search, "
             f"{len(by_reach['record'])} record, {len(by_reach['gap'])} known gap"]
    reach_of = {i["id"]: f"gap: {i['gap']}" if i.get("gap") else _reach(i) for i in targets}
    ids_by_about = {(inventory.group_of(i), i["about"]): i["id"] for i in targets}
    for group, abouts in sorted(missing.items()):
        marked = [f"{a} [{reach_of[ids_by_about[(group, a)]]}]" for a in abouts]
        shown = ", ".join(marked[:8]) + (f", and {len(marked) - 8} more" if len(marked) > 8 else "")
        lines.append(f"  {group}: {len(abouts)} missing: {shown}")
    return lines, missing


def report(data: dict) -> tuple[str, dict]:
    lines = [f"{len(data['games'])} games read"]
    missing: dict[str, list[str]] = {}
    for path, values in data["seen"].items():
        lines.append(f"\n{path}")
        for v, gs in sorted(values.items(), key=lambda kv: -len(kv[1])):
            lines.append(f"  {v}: {len(set(gs))} game(s)")
        if not values:
            lines.append("  (no game reaches this field)")
    lines.append("\nKinds of game")
    for kind, gs in sorted(data["kinds"].items()):
        lines.append(f"  {kind}: {', '.join(sorted(set(gs)))}")
    for kind in games.CHECKS:
        if kind not in data["kinds"]:
            lines.append(f"  {kind}: NO GAME")
    inv_lines, inv_missing = inventory_report(data.get("inventory", {}))
    lines += inv_lines
    missing["inventory"] = inv_missing
    missing["inventory_by_reach"] = missing_by_reach(data.get("inventory", {}))
    return "\n".join(lines), missing


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run", type=Path, help="a compare --out folder")
    ap.add_argument("--label", help="which build's stat files to read (default: the first)")
    a = ap.parse_args(argv)
    data = collect(a.run, a.label)
    text, missing = report(data)
    print(text)
    (a.run / "coverage.json").write_text(json.dumps({**data, "not_reached": missing}, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
