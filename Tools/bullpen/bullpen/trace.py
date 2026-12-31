"""Values in the game's memory frame by frame, by their names in mssb-dtk, printed when they change.

    python -m bullpen.lab run single_to_center --trace g_BallsStrikesOuts.outs "g_Runners[1].currentBase" HomeScore

    with Tracing(["runners", "HomeScore"]) as tracing, Bullpen(hud=...) as pen:    # or in Python
        play.play_plan(pen, plan)
        print("\\n".join(tracing.lines(pen)))

A field is one of:
    g_Pitcher.anyCurveInput         a global and its member, as in the decomp's headers. Members of
                                    members and indices work: g_Scores.scores[0].total
    g_Runners[*].currentBase        the same for the batter and the three runners
    HomeScore                       a name from msb.A
    0x80890B2A:u8                   an address and a type (u8, s8, u16, s16, u32, s32, f32)
    runners, outs, play, score      a group (GROUPS)

A name only says what someone thought the value was. Watch it change before relying on it.

    python -m bullpen.trace g_Pitcher.anyCurveInput     where a field is
    python -m bullpen.trace --search curve              members whose name has this in it
"""

from __future__ import annotations

import argparse
import functools
import re
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import msb, symbols
from .client import Bullpen, BullpenError

_FORMATS = {"u8": "B", "s8": "b", "u16": "H", "s16": "h", "u32": "I", "s32": "i", "f32": "f",
            "int": "i", "BOOL": "i", "bool": "B", "char": "b", "short": "h", "float": "f"}
_RUNNER = ("runnerStatus", "currentBase", "nextBase", "outType", "stealing")
GROUPS = {
    "play": ["GameControlStateCurr", "PitchThrown", "LiveBallReason", "EndOfGameFlag", "FinalResult"],
    "outs": ["Outs", "NumOutsDuringPlay", "g_BallsStrikesOuts.forcedOutToEndInningInd"],
    "score": ["AwayScore", "HomeScore", "g_Scores.rbisWaitingToBeAddedToScore",
              "storedInningInfo.rbisWaitingToBeAddedToScoreStored"],
    "runners": [f"{0x8088EE18 + i * msb.RUNNER_SIZE + at:#x}:u8={who}.{what}" for i, who in
                enumerate(("batter", "1B", "2B", "3B"))
                for what, at in (("status", 0x123), ("base", 0x125), ("next", 0x127), ("out", 0x12C), ("steal", 0x14E))],
}


@dataclass(frozen=True)
class Field:
    name: str
    addr: int
    type: str

    @property
    def size(self) -> int:
        return struct.calcsize(_FORMATS[self.type])

    def value(self, raw: bytes) -> Any:
        v = struct.unpack(">" + _FORMATS[self.type], raw)[0]
        return round(v, 3) if self.type == "f32" else v


# ---- Names from the decomp's headers ----

_MEMBER = re.compile(r"^\s*/\*\s*(?:0x)?([0-9A-Fa-f]+)\s*\*/\s*(?:const\s+|struct\s+)*(E\(\s*(\w+)\s*,\s*\w+\s*\)|\w+)\s+"
                     r"(\**)(\w+)((?:\[\w+\])*)\s*;", re.M)
_STRUCT = re.compile(r"typedef\s+struct\s*\w*\s*\{(.*?)^\}\s*(\w+)\s*;([^\n]*)", re.S | re.M)
_EXTERN = re.compile(r"^extern\s+(\w+)\s+(\w+)((?:\[\w*\])*)\s*;", re.M)


@functools.lru_cache(maxsize=1)
def _headers() -> tuple[dict, dict, dict]:
    """(structs: {type: {member: (offset, type, dims)}}, their sizes, globals: {name: type})."""
    structs, sizes, found = {}, {}, {}
    for path in sorted((symbols.dtk_dir() / "include").rglob("*.h")):
        text = path.read_text(encoding="utf-8", errors="replace")
        for body, name, after in _STRUCT.findall(text):
            members = {}
            for offset, whole, enum, pointer, member, dims in _MEMBER.findall(body):
                members[member] = (int(offset, 16), "u32" if pointer else enum or whole,
                                   [int(d, 0) if d[0].isdigit() else 0 for d in re.findall(r"\[(\w+)\]", dims)])
            structs[name] = members
            if m := re.search(r"size:?\s*(0x[0-9A-Fa-f]+)", after):
                sizes[name] = int(m[1], 16)
        for kind, name, _ in _EXTERN.findall(text):
            found[name] = kind
    return structs, sizes, found


@functools.lru_cache(maxsize=1)
def _addresses() -> dict[str, tuple[int, int]]:
    """{global: (address in a game, size)}, from the symbol files."""
    out = {}
    for rel, path in (("main", symbols.dtk_dir() / "config/GYQE01/symbols.txt"),
                      ("game", symbols.dtk_dir() / "config/GYQE01/game/symbols.txt")):
        for m in re.finditer(r"^(\w+) = (\.\w+):0x([0-9A-Fa-f]+); // type:object size:0x([0-9A-Fa-f]+)",
                             path.read_text(encoding="utf-8", errors="replace"), re.M):
            base = 0 if rel == "main" else symbols.REL_BASES["game"].get(m[2])
            if base is not None:
                out[m[1]] = (base + int(m[3], 16), int(m[4], 16))
    return out


def _size(kind: str) -> int:
    if kind in _FORMATS:
        return struct.calcsize(_FORMATS[kind])
    if size := _headers()[1].get(kind):
        return size
    raise BullpenError(f"the headers don't give the size of {kind}, so give the address instead")


def field(text: str) -> Field:
    text, _, label = text.partition("=")
    if m := re.fullmatch(r"(0x[0-9A-Fa-f]{8}):(\w+)", text):
        if m[2] not in _FORMATS:
            raise BullpenError(f"{m[2]} isn't a type: use {', '.join(list(_FORMATS)[:7])}")
        return Field(label or text, int(m[1], 16), m[2])
    if hasattr(msb.A, text):
        size = {"AwayScore": "u16", "HomeScore": "u16", "BattingTeam": "u32", "FieldingTeam": "u32"}.get(text, "u8")
        return Field(label or text, getattr(msb.A, text), size)
    parts = re.findall(r"(\w+)((?:\[\d+\])*)", text)
    structs, _, globals_ = _headers()
    name, dims = parts[0]
    if name not in _addresses():
        raise BullpenError(f"no global {name} in the decomp's symbols, nor in msb.A")
    addr, whole = _addresses()[name]
    kind = globals_.get(name)
    if kind is None:
        raise BullpenError(f"no header declares {name}, so its members aren't known. It's at {addr:#x}")
    for i in re.findall(r"\d+", dims):
        addr += int(i) * _size(kind)
    for member, dims in parts[1:]:
        if member not in structs.get(kind, {}):
            near = [m for m in structs.get(kind, {}) if member.lower() in m.lower()][:8]
            raise BullpenError(f"{kind} has no {member}" + (f"; it has {', '.join(near)}" if near else ""))
        offset, kind, shape = structs[kind][member]
        addr += offset
        given = [int(i) for i in re.findall(r"\d+", dims)]
        for n, i in enumerate(given):
            step = _size(kind)
            for d in shape[n + 1:]:
                step *= d
            addr += i * step
    if kind not in _FORMATS:
        raise BullpenError(f"{text} is a whole {kind}: name one of its members")
    return Field(label or text, addr, kind)


def fields(texts: list[str]) -> list[Field]:
    out = []
    for text in texts:
        for t in GROUPS.get(text, [text]):
            # g_Runners[*].x is all four runners' x
            out += [field(t.replace("[*]", f"[{i}]", 1)) for i in range(4)] if "[*]" in t else [field(t)]
    return out


def search(word: str) -> list[str]:
    """Members of the game's globals whose name has word in it."""
    structs, _, globals_ = _headers()
    return [f"{g}.{m}" for g, kind in sorted(globals_.items()) if g in _addresses()
            for m in structs.get(kind, {}) if word.lower() in m.lower()]


# ---- Watching them ----

class Tracing:
    """Keeps the fields' values on every frame that games run inside it, each game's from its last
    restored snapshot."""

    def __init__(self, names: list[str]):
        self.fields = fields(names)
        self.samples: dict[int, list[tuple[int, bytes]]] = {}
        self._length = sum(f.size for f in self.fields)

    def __enter__(self) -> "Tracing":
        self._call, tracing = Bullpen.call, self

        def call(pen: Bullpen, cmd: str, **params) -> dict:
            if cmd == "restore":
                tracing.samples.pop(id(pen), None)
            if cmd != "run" or params.get("every") or not tracing.fields:
                return tracing._call(pen, cmd, **params)
            wanted = params.get("read") or []
            params.update(read=wanted + [{"addr": f.addr, "len": f.size} for f in tracing.fields], every=1)
            reply = tracing._call(pen, cmd, **params)
            seen, n = reply.pop("samples", []), 2 * tracing._length
            first = reply.get("frame", 0) - len(seen) + 1
            tracing.samples.setdefault(id(pen), []).extend(
                (first + i, bytes.fromhex(s[-n:])) for i, s in enumerate(seen))
            if wanted:
                reply["data"] = reply["data"][:-n]
            else:
                reply.pop("data", None)
            return reply
        Bullpen.call = call
        return self

    def __exit__(self, *exc) -> None:
        Bullpen.call = self._call

    def values(self, pen: Bullpen) -> list[tuple[int, dict[str, Any]]]:
        """[(frame, {name: value})], every frame."""
        out = []
        for frame, raw in self.samples.get(id(pen), []):
            at, row = 0, {}
            for f in self.fields:
                row[f.name] = f.value(raw[at:at + f.size])
                at += f.size
            out.append((frame, row))
        return out

    def lines(self, pen: Bullpen, limit: int = 400) -> list[str]:
        """One line for each frame where something changed, with what did."""
        out, last = [], None
        for frame, row in self.values(pen):
            if last is None:
                out.append(f"{frame:6}  " + "  ".join(f"{k}={v}" for k, v in row.items()))
            elif changed := [f"{k} {last[k]}>{v}" for k, v in row.items() if v != last[k]]:
                out.append(f"{frame:6}  " + "  ".join(changed))
            last = row
        return out[:limit] + ([f"... {len(out) - limit} more"] if len(out) > limit else [])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("fields", nargs="*")
    ap.add_argument("--search", metavar="WORD")
    a = ap.parse_args(argv)
    if a.search:
        print("\n".join(search(a.search)) or "nothing")
    try:
        for f in fields(a.fields):
            print(f"{f.name}  {f.addr:#x}  {f.type}")
    except BullpenError as e:
        print(e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
