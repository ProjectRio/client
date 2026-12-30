"""Compares two of the stat tracker's JSON outputs: values, key order and nesting.

The tracker builds JSON by hand, so the comparison keeps what a parser would throw away: each
object is read as its list of (key, value) pairs, so a key that moves, or appears twice, is a
difference. Whitespace isn't (the JSON writer step may change it); compare the raw text for that.

A few fields differ on every run, so they're checked for the right form and then masked:
GameID (random), Date - Start and Date - End (the wall clock) and Version (the build).
"""

from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass
from typing import Any


class Obj(list):
    """A JSON object as its (key, value) pairs, in the order written."""

    def keys(self) -> list[str]:
        return [k for k, _ in self]


def parse(text: str) -> tuple[Any, str | None]:
    """(value, None), or (None, error) if the text isn't JSON."""
    try:
        # strict=False reads a control character inside a string (asctime's newline, say) rather
        # than failing the whole output; the raw text comparison still sees it
        return json.loads(text, object_pairs_hook=Obj, strict=False), None
    except json.JSONDecodeError as e:
        return None, f"not JSON: {e}"


# ---- Fields that change from run to run ----

_HEX_ID = re.compile(r"^[0-9a-f]{1,13}$")          # 52 bits as lowercase hex
_UNIX_TIME = re.compile(r"^\d{9,11}$")
_LOCAL_TIME = re.compile(r"^[A-Z][a-z]{2} [A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d \d{4}$")  # asctime


def _mask_game_id(v: Any) -> tuple[Any, str | None]:
    if isinstance(v, str) and _HEX_ID.match(v):
        return "<GameID>", None
    return v, f"GameID {v!r} isn't up to 13 lowercase hex digits"


def _mask_date(v: Any) -> tuple[Any, str | None]:
    # The decoded file has the local time, the encoded one and Rio Web the unix time. Masked to
    # its kind, so a switch from one to the other is still a difference
    if isinstance(v, str) and _UNIX_TIME.match(v):
        return "<unix time>", None
    if isinstance(v, str) and _LOCAL_TIME.match(v):
        return "<local time>", None
    return v, f"date {v!r} is neither a unix time nor a local time"


def _mask_version(v: Any) -> tuple[Any, str | None]:
    if isinstance(v, str) and v:
        return "<Version>", None
    return v, f"Version {v!r} is empty or not a string"


VOLATILE = {
    "GameID": _mask_game_id,
    "Date - Start": _mask_date,
    "Date - End": _mask_date,
    "Version": _mask_version,
}


@dataclass
class Masked:
    value: Any
    problems: list[str]
    game_ids: set[str]
    # (the string as written, its mask) for each masked string, to mask the raw text too
    replaced: list[tuple[str, str]]


def mask(value: Any) -> Masked:
    """The value with the run-to-run fields masked, the fields that had the wrong form, and the
    game ids seen (every output of one game must carry the same one)."""
    problems: list[str] = []
    ids: set[str] = set()
    replaced: list[tuple[str, str]] = []

    def walk(v: Any, path: str) -> Any:
        if isinstance(v, Obj):
            out = Obj()
            for k, item in v:
                p = f"{path}/{k}" if path else k
                if k in VOLATILE and not isinstance(item, (Obj, list)):
                    if k == "GameID" and isinstance(item, str):
                        ids.add(item)
                    masked, problem = VOLATILE[k](item)
                    if problem:
                        problems.append(f"{p}: {problem}")
                    elif isinstance(item, str):
                        replaced.append((item, masked))
                    out.append((k, masked))
                else:
                    out.append((k, walk(item, p)))
            return out
        if isinstance(v, list):
            return [walk(item, f"{path}/{i}") for i, item in enumerate(v)]
        return v

    return Masked(walk(value, ""), problems, ids, replaced)


def masked_text(text: str, m: Masked) -> str:
    """The raw text with the masked strings replaced, so two runs' texts can be compared for
    formatting."""
    for original, masked in m.replaced:
        text = text.replace(json.dumps(original), json.dumps(masked))
    return text


# ---- Differences ----

@dataclass
class Difference:
    path: str      # keys and list indices from the top, joined with /; "" is the whole output
    kind: str      # changed, added, removed, order, duplicate
    base: Any = None
    new: Any = None

    def describe(self) -> str:
        where = self.path or "(top)"
        if self.kind == "changed":
            return f"{where}: {_short(self.base)} -> {_short(self.new)}"
        if self.kind == "added":
            return f"{where}: added {_short(self.new)}"
        if self.kind == "removed":
            return f"{where}: removed (was {_short(self.base)})"
        if self.kind == "order":
            # Just the stretch that moved: trim what's the same at both ends
            b, n = list(self.base), list(self.new)
            i = 0
            while i < len(b) and b[i] == n[i]:
                i += 1
            j = 0
            while j < len(b) - i and b[-1 - j] == n[-1 - j]:
                j += 1
            before = f"after {b[i - 1]!r}: " if i else ""
            return f"{where}: keys reordered, {before}{b[i:len(b) - j]} -> {n[i:len(n) - j]}"
        if self.kind == "duplicate":
            return f"{where}: key written {self.base} time(s) in base, {self.new} in new"
        return f"{where}: {self.kind}"


def _short(v: Any, limit: int = 120) -> str:
    text = json.dumps(plain(v))
    return text if len(text) <= limit else text[:limit - 3] + "..."


def plain(v: Any) -> Any:
    """Obj back to dicts and lists (a key written twice keeps its last value)."""
    if isinstance(v, Obj):
        return {k: plain(x) for k, x in v}
    if isinstance(v, list):
        return [plain(x) for x in v]
    return v


def same_scalar(a: Any, b: Any) -> bool:
    # 1, 1.0 and True are equal in Python but not in the file
    return type(a) is type(b) and a == b


def diff(base: Any, new: Any, path: str = "") -> list[Difference]:
    if isinstance(base, Obj) and isinstance(new, Obj):
        return _diff_obj(base, new, path)
    if isinstance(base, list) and isinstance(new, list) and \
            not isinstance(base, Obj) and not isinstance(new, Obj):
        out = []
        for i in range(min(len(base), len(new))):
            out += diff(base[i], new[i], _join(path, str(i)))
        for i in range(len(new), len(base)):
            out.append(Difference(_join(path, str(i)), "removed", base=base[i]))
        for i in range(len(base), len(new)):
            out.append(Difference(_join(path, str(i)), "added", new=new[i]))
        return out
    if isinstance(base, (Obj, list)) or isinstance(new, (Obj, list)) or not same_scalar(base, new):
        return [Difference(path, "changed", base, new)]
    return []


def _diff_obj(base: Obj, new: Obj, path: str) -> list[Difference]:
    out: list[Difference] = []
    bk, nk = base.keys(), new.keys()
    for k in dict.fromkeys(bk + nk):
        if bk.count(k) != nk.count(k) and bk.count(k) and nk.count(k):
            out.append(Difference(_join(path, k), "duplicate", bk.count(k), nk.count(k)))
    common = [k for k in dict.fromkeys(bk) if k in nk]
    order_b = [k for k in bk if k in common]
    order_n = [k for k in nk if k in common]
    if order_b != order_n:
        out.append(Difference(path, "order", order_b, order_n))
    # Pair the n-th occurrence of a key in one with the n-th in the other
    seen: dict[str, int] = {}
    new_items: dict[tuple[str, int], Any] = {}
    for k, v in new:
        new_items[(k, seen.get(k, 0))] = v
        seen[k] = seen.get(k, 0) + 1
    seen = {}
    for k, v in base:
        n = seen.get(k, 0)
        seen[k] = n + 1
        if (k, n) in new_items:
            out += diff(v, new_items.pop((k, n)), _join(path, k))
        else:
            out.append(Difference(_join(path, k), "removed", base=v))
    for (k, _), v in new_items.items():
        out.append(Difference(_join(path, k), "added", new=v))
    return out


def _join(path: str, key: str) -> str:
    return f"{path}/{key}" if path else key


def allowed(stream: str, d: Difference, patterns: list[str]) -> bool:
    """patterns match "<stream>:<path>", e.g. "*:Format Version" for a new top-level key in every
    output, or "stat/decoded.*:Events/*/Pitch/Spin" for one key of every event in one file."""
    target = f"{stream}:{d.path}"
    return any(fnmatch.fnmatchcase(target, p) for p in patterns)
