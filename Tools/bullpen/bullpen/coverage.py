"""What the kept games cover, from the stat files of a compare run: for each coded field of the
stat file, the values some game reaches and the ones none does, plus the kinds of game played.
The values no game reaches are the to-do list for new scenarios (scenarios.py).

    python -m bullpen.coverage <compare --out folder> [--label base]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pyrio

from . import capture, games, inventory, jsondiff

# Decoded stat file fields and the pyrio enum that lists every value they can take. A path is
# keys joined with /, * matching any key (each runner, each fielder).
FIELDS: dict[str, type] = {
    "Events/*/Result of AB": pyrio.AtBatResult,
    "Events/*/Dead Ball Reason": pyrio.DeadBallReason,
    "Events/*/Runner */Out Type": pyrio.OutType,
    "Events/*/Runner */Steal": pyrio.StealType,
    "Events/*/Pitch/Pitch Type": pyrio.PitchType,
    "Events/*/Pitch/Charge Type": pyrio.ChargeType,
    "Events/*/Pitch/Type of Swing": pyrio.SwingType,
    "Events/*/Pitch/Contact/Type of Contact": pyrio.ContactType,
    "Events/*/Pitch/Contact/Star Swing Five-Star": pyrio.MoonshotStatus,
    "Events/*/Pitch/Contact/Input Direction - Push/Pull": pyrio.PushPull,
    "Events/*/Pitch/Contact/Contact Result - Primary": pyrio.PrimaryContactResult,
    "Events/*/Pitch/Contact/Contact Result - Secondary": pyrio.SecondaryContactResult,
    "Events/*/Pitch/Contact/* Fielder/Fielder Action": pyrio.FielderAction,
    "Events/*/Pitch/Contact/* Fielder/Fielder Bobble": pyrio.FielderBobble,
    "Events/*/Pitch/Contact/* Fielder/Fielder Manual Selected": pyrio.ManualSelect,
}

# Fields with no enum: just list the values seen
SEEN_ONLY = [
    "StadiumID", "Innings Selected", "Netplay", "Quitter Team", "TagSetID",
    "Events/*/Pitch/Star Pitch", "Events/*/Star Chance", "Events/*/Num Outs During Play",
    "Events/*/Pitch/Contact/* Fielder/Fielder Jump", "Events/*/Pitch/Contact/* Fielder/Fielder Swap",
]


def _labels(enum: type) -> list[str]:
    return [getattr(m, "label", m.name) for m in enum]


def _values(obj, path: list[str]) -> list:
    return games._values(obj, path)


def collect(run_dir: Path, label: str | None = None) -> dict:
    """{path: {value: [games]}} over the decoded stat files of a compare run, plus game kinds."""
    run_dir = Path(run_dir)
    seen: dict[str, dict[str, list[str]]] = {p: {} for p in list(FIELDS) + SEEN_ONLY}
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
        if stat is None:
            continue
        played.append(game_dir.name)
        for path in seen:
            for v in _values(stat, path.split("/")):
                if not isinstance(v, (jsondiff.Obj, list)):
                    seen[path].setdefault(str(v), []).append(game_dir.name)
        for name, check in games.CHECKS.items():
            if check(stat):
                kinds.setdefault(name, []).append(game_dir.name)
        for stream in capture.streams(writes):
            kinds.setdefault(f"writes {stream}", []).append(game_dir.name)
        huds = [jsondiff.parse(w.text)[0] for w in writes if w.stream == "hud/decoded.hud.json"]
        log_path = game_dir / use / "emulator_stdout.log"
        log = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
        for item in items:
            if inventory.reached(item, stat, huds, log):
                reached.setdefault(item["id"], []).append(game_dir.name)
    return {"games": played, "seen": seen, "kinds": kinds, "inventory": reached}


def inventory_report(reached: dict[str, list[str]], items: list[dict] | None = None) -> tuple[list[str], dict]:
    """Lines on the inventory's targets: how many some game reaches, and the rest by table."""
    items = inventory.load() if items is None else items
    targets = [i for i in items if i["class"] == "target"]
    missing: dict[str, list[str]] = {}
    no_detector = 0
    for i in targets:
        if i["id"] in reached:
            continue
        if not i.get("detector"):
            no_detector += 1
        group = i["id"].rsplit(".", 2 if i["id"].count(".") >= 3 else 1)[0]
        missing.setdefault(group, []).append(i["about"])
    hit = sum(1 for i in targets if i["id"] in reached)
    lines = [f"\nInventory: {hit} of {len(targets)} targets reached"
             + (f" ({no_detector} have no detector yet)" if no_detector else "")]
    for group, abouts in sorted(missing.items()):
        shown = ", ".join(abouts[:8]) + (f", and {len(abouts) - 8} more" if len(abouts) > 8 else "")
        lines.append(f"  {group}: {len(abouts)} missing: {shown}")
    return lines, missing


def report(data: dict) -> tuple[str, dict]:
    lines = [f"{len(data['games'])} games read"]
    missing: dict[str, list[str]] = {}
    for path, values in data["seen"].items():
        enum = FIELDS.get(path)
        lines.append(f"\n{path}")
        for v, gs in sorted(values.items(), key=lambda kv: -len(kv[1])):
            lines.append(f"  {v}: {len(set(gs))} game(s)")
        if enum is not None:
            miss = [label for label in _labels(enum) if label not in values]
            if miss:
                missing[path] = miss
                lines.append(f"  NOT REACHED: {', '.join(miss)}")
    lines.append("\nKinds of game")
    for kind, gs in sorted(data["kinds"].items()):
        lines.append(f"  {kind}: {', '.join(sorted(set(gs)))}")
    for kind in games.CHECKS:
        if kind not in data["kinds"]:
            lines.append(f"  {kind}: NO GAME")
    inv_lines, inv_missing = inventory_report(data.get("inventory", {}))
    lines += inv_lines
    missing["inventory"] = inv_missing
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
