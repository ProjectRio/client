"""The game memory a recording keeps for the stat tracker (tracker_memory.json).

    python -m bullpen.tracker_memory        # rebuild the list; needs a checkout of mssb-dtk

The list is every structure holding an address MSB_StatTracker names, taken whole from mssb-dtk's
symbols, so a tracker that starts reading another field of, say, g_Ball works on recordings already
made. Only big structures are cut down, to the parts around the addresses.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from .client import REPO, WORKSPACE
from .symbols import REL_BASES

FILE = Path(__file__).resolve().parents[1] / "tracker_memory.json"
WHOLE_UP_TO = 0x2000   # bigger structures are kept in WINDOW-sized parts
WINDOW = 0x200
EXTRA = [
    # The game's own at-bat log and line score, which the answer key reads and the tracker doesn't
    (0x80353260, 0x80353B98 - 0x80353260, "lbl_80353260 to StatsScreenScores"),
    # logContact reads the batter's stick at g_Controls[port], and the CPU's port is past its end
    (0x80893968, 0x40, "abResultList"),
]


def regions() -> list[tuple[int, int]]:
    """(address, size) of each region, as the emulator's record command takes them."""
    return [(int(r["address"], 16), r["size"]) for r in json.loads(FILE.read_text())]


def _symbols(decomp: Path) -> list[tuple[int, int, str]]:
    out = []
    for path, base in ((decomp / "config/GYQE01/symbols.txt", 0),
                       (decomp / "config/GYQE01/game/symbols.txt", REL_BASES["game"][".bss"])):
        for name, section, address, size in re.findall(
                r"^(\S+) = (\.\w+):0x([0-9A-F]+); // type:object size:0x([0-9A-F]+)", path.read_text(), re.M):
            if base == 0 or section == ".bss":
                out.append((int(address, 16) + base, int(size, 16), name))
    return sorted(out)


def derive(decomp: Path = WORKSPACE / "mssb-dtk") -> list[dict]:
    source = "".join((REPO / "Source/Core/Core" / f"MSB_StatTracker.{x}").read_text() for x in ("h", "cpp"))
    code = re.sub(r"//.*", "", source)
    addresses = {int(a, 16) for a in re.findall(r"0x(80[0-9A-Fa-f]{6})\b", code)}
    symbols = _symbols(decomp)
    parts: list[tuple[int, int, str]] = list(EXTRA)
    for a in addresses:
        start, size, name = next((s for s in symbols if s[0] <= a < s[0] + s[1]),
                                 (a - a % WINDOW, WINDOW, "unnamed"))
        if size > WHOLE_UP_TO:
            window = max(start, a - a % WINDOW)
            start, size = window, min(start + size, a - a % WINDOW + WINDOW) - window
        parts.append((start, size, name))
    merged: list[list] = []
    for start, size, name in sorted(parts):
        start, end = start & ~3, (start + size + 3) & ~3
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
            merged[-1][2].add(name)
        else:
            merged.append([start, end, {name}])
    return [{"address": f"0x{s:08X}", "size": e - s, "holds": ", ".join(sorted(n))} for s, e, n in merged]


def main() -> int:
    found = derive()
    FILE.write_text("[\n" + ",\n".join("  " + json.dumps(r) for r in found) + "\n]\n")
    print(f"{len(found)} regions, {sum(r['size'] for r in found)} bytes, in {FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
