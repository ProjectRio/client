"""The testing inventory: every edge case, state machine path and coded value of the stat tracker
that a game should reach, kept in Tools/bullpen/inventory.json, with inventory.md made from it.

    python -m bullpen.inventory --from-tracker   regenerate the enum items from MSB_StatTracker.h
    python -m bullpen.inventory --markdown       write inventory.md from inventory.json

Each item:
    id          stable name, e.g. "value.AtBatResult.Walk (BB)"
    kind        "value" (one value of a coded field), "internal" (a value of an enum the tracker
                branches on but doesn't write) or "path" (an edge case or state machine path,
                written by hand in the sweep)
    about       what it is
    where       where it is in the code, by file and function or table, not line
    class       "target" (a game should reach it), "internal" (reached through the tracker's
                state, not the stat file) or "unreasonable" (left out, with the reason)
    reason      why it's internal or unreasonable
    categories  what kind of game reaches it (at-bat, baserunning, fielding, game-flow, pause,
                hud, web, roster); compare --category uses these
    detector    how a run shows it was reached: {"value": {"stream": "stat"|"hud", "paths": [keys, ...],
                "equals": label}} (each path a list of keys, "*" matching any) on the decoded stat file or any decoded HUD write, {"log": regex} on the emulator's output, or null until
                one is written
    gap         set for a known gap no game can reach yet (e.g. "quit", "netplay")

--from-tracker rewrites only the items it made ("source": "tracker"). To change one's class,
reason or categories, set them in its "override", which regenerating keeps, with "gap" and "notes". Items written by hand are left alone.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BULLPEN = HERE.parent
REPO = BULLPEN.parent.parent
TRACKER_H = REPO / "Source" / "Core" / "Core" / "MSB_StatTracker.h"
TRACKER_CPP = REPO / "Source" / "Core" / "Core" / "MSB_StatTracker.cpp"
INVENTORY = BULLPEN / "inventory.json"
MARKDOWN = BULLPEN / "inventory.md"

# Fields people set, which regenerating keeps. "override" holds a person's class, reason or
# categories for a generated item, laid over what the rules below give it.
KEPT = ("override", "gap", "notes")

# Where getStatJSON's decode() calls write, by the record the value comes from
_RECORD_PATHS = {
    "m_game_info.": "",
    "char_summary.": "Character Game Stats/*/",
    "event.": "Events/*/",
    "runner_info->": "Events/*/Runner */",
    "pitch->": "Events/*/Pitch/",
    "contact->": "Events/*/Pitch/Contact/",
    "fielder->": "Events/*/Pitch/Contact/* Fielder/",
}

# Characters are covered by role, not just somewhere in a game
_CHARACTER_ROLES = {
    "batter": [["Events", "*", "Runner Batter", "Runner Char Id"]],
    "runner": [["Events", "*", f"Runner {b}", "Runner Char Id"] for b in ("1B", "2B", "3B")],
    "pitcher": [["Events", "*", "Pitch", "Pitcher Char Id"]],
    "fielder": [["Events", "*", "Pitch", "Contact", "* Fielder", "Fielder Character"]],
}

_CATEGORIES = {
    "AtBatResult": ["at-bat"], "DeadBallReason": ["at-bat"], "Pitch": ["at-bat"],
    "ChargePitch": ["at-bat"], "Swing": ["at-bat"], "Contact": ["at-bat"], "MoonShot": ["at-bat"],
    "Stick": ["at-bat"], "PrimaryContactResult": ["at-bat"], "SecondaryContactResult": ["at-bat"],
    "Out": ["baserunning"], "Steal": ["baserunning"],
    "Position": ["fielding"], "Action": ["fielding"], "ManualSelect": ["fielding"], "Bobble": ["fielding"],
    "Character": ["roster"], "Stadium": ["roster"], "Logo": ["roster"], "Hand": ["roster"],
    "QuitterTeam": ["game-flow"], "PitchResult": ["at-bat"],
}

# pyrio's enum for each decode type, to check the two agree (pyrio reads these files)
_PYRIO = {
    "AtBatResult": "AtBatResult", "DeadBallReason": "DeadBallReason", "Out": "OutType",
    "Steal": "StealType", "Pitch": "PitchType", "ChargePitch": "ChargeType", "Swing": "SwingType",
    "Contact": "ContactType", "MoonShot": "MoonshotStatus", "Stick": "PushPull",
    "PrimaryContactResult": "PrimaryContactResult", "SecondaryContactResult": "SecondaryContactResult",
    "Action": "FielderAction", "Bobble": "FielderBobble", "ManualSelect": "ManualSelect",
    "Character": "Character", "Stadium": "Stadium", "Logo": "TeamName", "Hand": "Hand",
    "Position": "Position", "PitchResult": "PitchResult",
}

# The enums the tracker branches on but never writes
_INTERNAL_ENUMS = ("GAME_STATE", "EVENT_STATE", "SPECIAL_LIVE_BALL_REASON", "BALL_RESULT_TYPE",
                   "GAME_CONTROL_STATE")

# Enum classes that mirror a decode table, whose codes should match it
_MIRRORS = {
    "OUT_TYPE": "cOutType", "AT_BAT_RESULT": "cAtBatResult", "DEAD_BALL_REASON": "cDeadBallReason",
    "PRIMARY_CONTACT_RESULT": "cPrimaryContactResult", "SECONDARY_CONTACT_RESULT": "cSecondaryContactResult",
    "MOON_SHOT_STATUS": "cMoonShotStatus",
}

_PLACEHOLDERS = {"Unknown": "the tracker's placeholder for a value it can't read",
                 "Inv": "the tracker's placeholder for a fielder with no position"}


def _int(text: str) -> int:
    return int(text, 0)


def parse_header(text: str) -> tuple[dict[str, list[tuple[str, int]]], dict[str, list[tuple[int, str]]]]:
    """(enums, tables): enum class name -> [(member, value)], table name -> [(code, label)]."""
    text = re.sub(r"//[^\n]*", "", text)
    enums: dict[str, list[tuple[str, int]]] = {}
    for m in re.finditer(r"enum class (\w+)\s*(?::\s*\w+)?\s*\{(.*?)\}", text, re.S):
        members, nxt = [], 0
        for part in m.group(2).split(","):
            part = part.strip()
            if not part:
                continue
            name, _, value = part.partition("=")
            nxt = _int(value.strip()) if value.strip() else nxt
            members.append((name.strip(), nxt))
            nxt += 1
        enums[m.group(1)] = members
    tables: dict[str, list[tuple[int, str]]] = {}
    for m in re.finditer(r"static const std::map<u(?:8|16|32), std::string> (\w+) = \{(.*?)\};", text, re.S):
        tables[m.group(1)] = [(_int(c), label) for c, label in
                              re.findall(r"\{\s*(0x[0-9A-Fa-f]+|\d+)\s*,\s*\"([^\"]*)\"\s*\}", m.group(2))]
    return enums, tables


def parse_decode(cpp: str) -> dict[str, str]:
    """decode() type -> the table it reads."""
    body = cpp[cpp.index("std::string StatTracker::decode("):]
    body = body[:body.index("\nvoid StatTracker::")]
    return dict(re.findall(r'type == "(\w+)"\)\{\s*if \((\w+)\.count', body))


def stat_paths(cpp: str, header: str, writer: str = "getStatJSON") -> dict[str, list[list[str]]]:
    """decode() type -> the decoded paths a writer (getStatJSON or getHUDJSON) writes it to.
    For the HUD only the game's own keys are placed; its event keys are the stat file's."""
    start = cpp.index(f"std::string StatTracker::{writer}(")
    body = cpp[start:cpp.index("\nstd::", start + 1)]
    records = _RECORD_PATHS if writer == "getStatJSON" else {"m_game_info.": ""}
    names = dict(re.findall(r'TrackerAdr<\w+>\s+(\w+)\s*=\s*TrackerAdr<\w+>\("([^"]+)"', header))
    names.update(re.findall(r'TrackerValue<\w+>\s+(\w+)\s*=\s*TrackerValue<\w+>\("([^"]+)"', header))
    out: dict[str, list[str]] = {}
    for line in body.splitlines():
        call = re.search(r'decode\("(\w+)",\s*([\w>.\-\[\]]+)', line)
        if not call:
            continue
        key = re.search(r'\\"([^"\\]+)\\":', line)
        if key:
            key = key.group(1)
        else:  # the key is a TrackerAdr's name: "\"" << contact->moon_shot.name << "\":"
            member = re.search(r'<<\s*\w+(?:->|\.)(\w+)\.name', line)
            key = names.get(member.group(1)) if member else None
        record = next((p for r, p in records.items() if call.group(2).startswith(r)), None)
        if writer != "getStatJSON" and record is None:
            continue
        if key is None or record is None:
            raise ValueError(f"can't place this decode() call in the stat file: {line.strip()}")
        path = (record.split("/")[:-1] if record else []) + [key]  # a key can hold a "/"
        out.setdefault(call.group(1), [])
        if path not in out[call.group(1)]:
            out[call.group(1)].append(path)
    return out


def _class_for(table: str, label: str, codes: list[int], written: bool) -> tuple[str, str]:
    if not written:
        return "unreasonable", "no decode() call writes this table to the stat file or the HUD"
    if label in _PLACEHOLDERS:
        return "unreasonable", _PLACEHOLDERS[label]
    if table == "cStadiumIdToStadiumName" and label == "Toy Field":
        return "unreasonable", "the minigames' stadium; the tracker records exhibition games"
    return "target", ""


def _internal_class(enum: str, member: str) -> tuple[str, str]:
    if member == "UNDEFINED":
        return "unreasonable", "the tracker's own not-set value"
    if enum == "GAME_CONTROL_STATE" and re.search(r"MINIGAME|TOY_FIELD|HOW_TO_PLAY|CHAMPIONSHIP", member):
        return "unreasonable", "a minigame or menu screen, outside the games the tracker records"
    return "internal", "the tracker branches on it but doesn't write it; reached through its state"


def generate(header: str, cpp: str) -> tuple[list[dict], list[str]]:
    """The tracker's items, and the problems found (tables that disagree with their enums)."""
    enums, tables = parse_header(header)
    decode_tables = parse_decode(cpp)
    paths = stat_paths(cpp, header)
    hud_paths = stat_paths(cpp, header, "getHUDJSON")
    problems: list[str] = []
    items: list[dict] = []
    for dtype, table in decode_tables.items():
        if table not in tables:
            problems.append(f"decode type {dtype} reads {table}, which isn't a table in the header")
            continue
        by_label: dict[str, list[int]] = {}
        for code, label in tables[table]:
            by_label.setdefault(label, []).append(code)
        stream = "stat" if dtype in paths else "hud"
        written = dtype in paths or dtype in hud_paths
        for label, codes in by_label.items():
            cls, reason = _class_for(table, label, codes, written)
            roles = _CHARACTER_ROLES if dtype == "Character" else \
                {"": paths.get(dtype) or hud_paths.get(dtype, [])}
            for role, role_paths in roles.items():
                about = f"{dtype} {label!r}" + (f" as {role}" if role else "")
                items.append({
                    "id": f"value.{dtype}.{label}" + (f".{role}" if role else ""),
                    "source": "tracker", "kind": "value", "about": about,
                    "where": f"MSB_StatTracker.h {table}", "codes": codes,
                    "class": cls, "reason": reason, "categories": list(_CATEGORIES.get(dtype, [])),
                    "detector": {"value": {"stream": stream, "paths": role_paths, "equals": label}}
                    if role_paths else None,
                })
    for dtype in paths:
        if dtype not in decode_tables and dtype not in ("StickVec", "QuitterTeam"):
            problems.append(f"getStatJSON decodes {dtype}, which decode() has no table for")
    for label in ("Home", "Away", "Crash", "None"):  # QuitterTeam is decoded in code, not a table
        items.append({
            "id": f"value.QuitterTeam.{label}", "source": "tracker", "kind": "value",
            "about": f"Quitter Team {label!r}", "where": "MSB_StatTracker.cpp decode QuitterTeam",
            "codes": [], "class": "target", "reason": "", "categories": ["game-flow"],
            "detector": {"value": {"stream": "stat", "paths": paths.get("QuitterTeam", [["Quitter Team"]]),
                                   "equals": label}},
        })
    for enum in _INTERNAL_ENUMS:
        for member, value in enums.get(enum, []):
            cls, reason = _internal_class(enum, member)
            items.append({
                "id": f"internal.{enum}.{member}", "source": "tracker", "kind": "internal",
                "about": f"{enum}::{member}", "where": f"MSB_StatTracker.h enum class {enum}",
                "codes": [value], "class": cls, "reason": reason, "categories": [], "detector": None,
            })
    for enum, table in _MIRRORS.items():
        if enum not in enums or table not in tables:
            problems.append(f"{enum} or {table} is missing from the header")
            continue
        codes = {c for c, _ in tables[table]}
        for member, value in enums[enum]:
            if value not in codes:
                problems.append(f"{enum}::{member} ({value:#x}) has no entry in {table}")
    return items, problems


def check_pyrio(header: str, cpp: str) -> list[str]:
    """Labels the tracker writes that pyrio's enum lacks, and the other way round."""
    try:
        import pyrio
    except ImportError:
        return ["pyrio isn't installed, so its enums weren't checked"]
    _, tables = parse_header(header)
    out = []
    for dtype, table in parse_decode(cpp).items():
        enum = getattr(pyrio, _PYRIO.get(dtype, ""), None)
        if enum is None or table not in tables:
            continue
        ours = {label for _, label in tables[table]}
        theirs = {str(getattr(m, "label", m.name)) for m in enum}
        for label in sorted(ours - theirs):
            out.append(f"pyrio.{enum.__name__} has no {label!r} ({table} writes it)")
        for label in sorted(theirs - ours):
            out.append(f"pyrio.{enum.__name__} has {label!r}, which {table} never writes")
    return out


def reached(item: dict, stat, huds: list, log: str = "") -> bool:
    """Whether one game's run meets the item's detector: its decoded stat file, decoded HUD
    writes and emulator output."""
    det = item.get("detector") or {}
    if "value" in det:
        from . import games  # games imports nothing from here, so no cycle
        v = det["value"]
        docs = [stat] if v.get("stream", "stat") == "stat" else huds
        return any(str(x) == v["equals"] for doc in docs if doc is not None
                   for path in v["paths"] for x in games._values(doc, list(path)))
    if "log" in det:
        return re.search(det["log"], log) is not None
    return False


def load(path: Path = INVENTORY) -> list[dict]:
    if not Path(path).exists():
        return []
    return json.loads(Path(path).read_text(encoding="utf-8"))["items"]


def save(items: list[dict], path: Path = INVENTORY) -> None:
    doc = {"about": "The stat tracker's testing inventory. See bullpen/inventory.py.", "items": items}
    Path(path).write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def merge(old: list[dict], new: list[dict]) -> tuple[list[dict], list[str], list[str]]:
    """New tracker items with the kept fields of the old, then the hand-written items.
    Also returns the ids added and the tracker ids that went away."""
    before = {i["id"]: i for i in old if i.get("source") == "tracker"}
    merged = []
    for item in new:
        prev = before.get(item["id"])
        if prev:
            item.update({k: prev[k] for k in KEPT if k in prev})
        item.update(item.get("override", {}))
        merged.append(item)
    ids = {i["id"] for i in new}
    added = [i["id"] for i in new if i["id"] not in before]
    gone = [i for i in before if i not in ids]
    return merged + [i for i in old if i.get("source") != "tracker"], added, gone


def markdown(items: list[dict]) -> str:
    lines = ["# Stat tracker testing inventory", "",
             "Made from `inventory.json` by `python -m bullpen.inventory --markdown`; don't edit it by hand.",
             "Whether a game covers an item depends on the games and the build, so a run's coverage report says that.", ""]
    counts: dict[str, int] = {}
    for i in items:
        counts[i["class"]] = counts.get(i["class"], 0) + 1
    lines.append(" · ".join(f"{n} {c}" for c, n in sorted(counts.items())))
    groups: dict[str, list[dict]] = {}
    for i in items:
        groups.setdefault(i["id"].rsplit(".", 2)[0] if i["kind"] != "path" else "path", []).append(i)
    for name, group in groups.items():
        lines += ["", f"## {name}", "", "| Item | Class | Categories | Detector |", "|---|---|---|---|"]
        for i in group:
            cls = i["class"] + (f": {i['reason']}" if i.get("reason") and i["class"] != "internal" else "")
            if i.get("gap"):
                cls += f" (known gap: {i['gap']})"
            det = "value" if (i.get("detector") or {}).get("value") else \
                  "log" if (i.get("detector") or {}).get("log") else "none yet"
            lines.append(f"| {i['about']} | {cls} | {', '.join(i.get('categories', []))} | {det} |")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from-tracker", action="store_true", help="regenerate the tracker's items")
    ap.add_argument("--markdown", action="store_true", help="write inventory.md")
    a = ap.parse_args(argv)
    items = load()
    status = 0
    if a.from_tracker:
        header = TRACKER_H.read_text(encoding="utf-8")
        cpp = TRACKER_CPP.read_text(encoding="utf-8")
        new, problems = generate(header, cpp)
        items, added, gone = merge(items, new)
        save(items)
        print(f"{len(new)} tracker items ({len(added)} new, {len(gone)} gone)")
        for i in gone:
            print(f"  gone: {i}")
        for p in problems + check_pyrio(header, cpp):
            print(f"  check: {p}")
    if a.markdown or a.from_tracker:
        MARKDOWN.write_text(markdown(items), encoding="utf-8")
    if not (a.from_tracker or a.markdown):
        ap.print_help()
    return status


if __name__ == "__main__":
    sys.exit(main())
