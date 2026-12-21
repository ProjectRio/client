"""Change manifests: the changes a piece of work means to make to the stat tracker's output, so a
compare run can sort every difference it finds. They live in Tools/bullpen/changes/ (see its
README), one per piece of work, and compare takes one with --changes:

    {"name": "Fielder throws",
     "why": "The fielding module adds throw records",
     "categories": ["fielding"],
     "changes": [
       {"path": "stat/*:Events/*/Pitch/Contact/* Fielder/Throw*", "kinds": ["added"]},
       {"path": "*:Format Version", "kinds": ["changed"]}],
     "must_change": [
       {"game": "double_play", "path": "stat/decoded.*:Events/*/Pitch/Contact/* Fielder/Throw*"}],
     "release_notes": ["- Each fielder's throws are recorded under `Throws`."]}

Each difference is then one of
  intended      it matches an entry of "changes" or "must_change" (or an --allow pattern)
  unexpected    it matches nothing: the run fails
and each "must_change" that no difference meets is
  not seen      an intended change that didn't happen: the run fails too. A fix that changes
                nothing, or misses its case, shows up this way.

A path is "<stream>:<path in the output>" with fnmatch patterns, as in jsondiff.allowed: keys and
list indices joined with /, "" for the whole output. The streams are hud/decoded.hud.json,
hud/hud.json, stat/<file> (decoded.*, quit.*, and the encoded file), web/populate_db,
web/ongoing_post, web/ongoing_update, and (all) for the order of the writes.
"kinds" (optional) limits an entry to some kinds of difference: changed, added, removed, order
(keys reordered), duplicate (a key written another number of times), and, for differences that
aren't in one output's JSON:
  frame    a write landed on another frame              path "(frame)"
  writes   an output written another number of times    path "(writes)"
  stream   an output only one build writes              path "(stream)"
  text     an output that isn't JSON, or whose text differs only in formatting   path "(text)"
  sequence outputs written in another order (stream "(all)")   path "(sequence)"
A must_change's "game" (optional) is the game it must happen in; without it, any game will do.

"categories" are the kinds of game the work is about: compare --changes plays only the games in
those categories (unless --all-games), and the report records them.
"release_notes" are Markdown lines for the release notes' For Stat Tool Developers section; the
report shows them, so they can be copied into the release.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from .client import BullpenError

CHANGES_DIR = Path(__file__).resolve().parents[1] / "changes"

KINDS = {"changed", "added", "removed", "order", "duplicate", "frame", "writes", "stream", "text",
         "sequence"}
TOP_KEYS = {"name", "why", "categories", "changes", "must_change", "release_notes", "notes"}
ENTRY_KEYS = {"path", "kinds", "game", "why"}

# One example of each stream, for checking that a pattern can match something
STREAMS = ["hud/decoded.hud.json", "hud/hud.json",
           "stat/decoded.<time>_Bullpen-Vs-CPU_<GameID>.json", "stat/<time>_Bullpen-Vs-CPU_<GameID>.json",
           "stat/quit.decode.<time>_Bullpen-Vs-CPU_<GameID>.json", "stat/quit.<time>_Bullpen-Vs-CPU_<GameID>.json",
           "web/populate_db", "web/ongoing_post", "web/ongoing_update", "(all)"]


@dataclass
class Entry:
    path: str
    kinds: list[str] = field(default_factory=list)
    game: str | None = None     # must_change only
    why: str = ""
    source: str = "manifest"    # or "--allow"

    def matches(self, stream: str, path: str, kind: str) -> bool:
        if self.kinds and kind not in self.kinds:
            return False
        return fnmatch.fnmatchcase(f"{stream}:{path}", self.path)

    def describe(self) -> str:
        kinds = f" ({', '.join(self.kinds)})" if self.kinds else ""
        game = f" in {self.game}" if self.game else ""
        return f"{self.path}{kinds}{game}"


@dataclass
class Manifest:
    name: str = ""
    why: str = ""
    categories: list[str] = field(default_factory=list)
    changes: list[Entry] = field(default_factory=list)
    must_change: list[Entry] = field(default_factory=list)
    release_notes: list[str] = field(default_factory=list)
    file: str | None = None      # the manifest's file name, without its folder
    sha256: str | None = None

    @property
    def empty(self) -> bool:
        return not (self.changes or self.must_change or self.file)

    def intended(self, stream: str, path: str, kind: str, game: str | None = None) -> Entry | None:
        """The entry a difference is intended by. A must_change entry intends its change too
        (in its game), so it needn't be listed twice."""
        for e in self.changes:
            if e.matches(stream, path, kind):
                return e
        for e in self.must_change:
            if (e.game is None or e.game == game) and e.matches(stream, path, kind):
                return e
        return None

    def with_allow(self, patterns: list[str]) -> "Manifest":
        """This manifest plus --allow patterns, each an intended change of any kind."""
        extra = [Entry(p, source="--allow") for p in patterns]
        return Manifest(self.name, self.why, self.categories, self.changes + extra,
                        self.must_change, self.release_notes, self.file, self.sha256)

    def to_json(self) -> dict:
        def entries(es):
            return [{k: v for k, v in (("path", e.path), ("kinds", e.kinds), ("game", e.game),
                                       ("why", e.why)) if v} for e in es if e.source == "manifest"]
        return {"name": self.name, "why": self.why, "categories": self.categories,
                "file": self.file, "sha256": self.sha256,
                "changes": entries(self.changes), "must_change": entries(self.must_change),
                "release_notes": self.release_notes}


# ---- Reading and checking a manifest ----

def check_pattern(pattern: str) -> str | None:
    """What's wrong with a "<stream>:<path>" pattern, or None."""
    if not isinstance(pattern, str) or not pattern:
        return "a path must be a non-empty string"
    if ":" not in pattern:
        return f"{pattern!r} has no ':' between the output and the path in it, e.g. \"stat/*:Average Ping\""
    stream, _, path = pattern.partition(":")
    if pattern.count("[") != pattern.count("]"):
        return f"{pattern!r} has an unclosed [ ] in it"
    if not stream:
        return f"{pattern!r} names no output before the ':' (use * for every output)"
    if not any(fnmatch.fnmatchcase(s, stream) for s in STREAMS):
        return (f"{pattern!r}: the output {stream!r} matches none of the tracker's outputs "
                f"(hud/..., stat/..., web/..., or (all)); a pattern for every output is \"*\"")
    if path.startswith("/") or path.endswith("/") or "//" in path:
        return f"{pattern!r}: keys are joined with single / and the path has no leading or trailing /"
    return None


def _entry(raw, where: str, must: bool) -> Entry:
    if isinstance(raw, str):
        raw = {"path": raw}
    if not isinstance(raw, dict):
        raise BullpenError(f"{where}: an entry is an object with a \"path\", or the path as a string")
    unknown = set(raw) - ENTRY_KEYS
    if unknown:
        raise BullpenError(f"{where}: unknown key(s) {', '.join(sorted(unknown))}; "
                           f"an entry has {', '.join(sorted(ENTRY_KEYS))}")
    if "path" not in raw:
        raise BullpenError(f"{where}: no \"path\" (\"<output>:<path>\")")
    problem = check_pattern(raw["path"])
    if problem:
        raise BullpenError(f"{where}: {problem}")
    kinds = raw.get("kinds", [])
    if not isinstance(kinds, list) or not all(isinstance(k, str) for k in kinds):
        raise BullpenError(f"{where}: \"kinds\" is a list of strings")
    bad = set(kinds) - KINDS
    if bad:
        raise BullpenError(f"{where}: unknown kind(s) {', '.join(sorted(bad))}; "
                           f"one of {', '.join(sorted(KINDS))}")
    if "game" in raw:
        if not must:
            raise BullpenError(f"{where}: \"game\" is only for must_change")
        if not isinstance(raw["game"], str) or not raw["game"]:
            raise BullpenError(f"{where}: \"game\" is a game's folder name in games/")
    return Entry(raw["path"], list(kinds), raw.get("game"), str(raw.get("why", "")))


def _strings(data: dict, key: str, where: str) -> list[str]:
    v = data.get(key, [])
    if isinstance(v, str):
        return [v]
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise BullpenError(f"{where}: \"{key}\" is a list of strings")
    return list(v)


def parse(data, name: str = "manifest") -> Manifest:
    """A manifest from its JSON value, checked: unknown keys, kinds and patterns are errors."""
    if not isinstance(data, dict):
        raise BullpenError(f"{name}: a manifest is a JSON object")
    unknown = set(data) - TOP_KEYS
    if unknown:
        raise BullpenError(f"{name}: unknown key(s) {', '.join(sorted(unknown))}; "
                           f"a manifest has {', '.join(sorted(TOP_KEYS))}")
    for key in ("name", "why"):
        if key in data and not isinstance(data[key], str):
            raise BullpenError(f"{name}: \"{key}\" is a string")
    for key in ("changes", "must_change"):
        if not isinstance(data.get(key, []), list):
            raise BullpenError(f"{name}: \"{key}\" is a list of entries")
    m = Manifest(
        name=data.get("name", name), why=data.get("why", ""),
        categories=_strings(data, "categories", name),
        changes=[_entry(e, f"{name} changes[{i}]", False) for i, e in enumerate(data.get("changes", []))],
        must_change=[_entry(e, f"{name} must_change[{i}]", True)
                     for i, e in enumerate(data.get("must_change", []))],
        release_notes=_strings(data, "release_notes", name))
    if not (m.changes or m.must_change):
        raise BullpenError(f"{name}: no changes or must_change: a change that means to change "
                           "nothing needs no manifest")
    return m


def load(path: Path) -> Manifest:
    """Reads a manifest file. A bare name is looked for in Tools/bullpen/changes/."""
    path = Path(path)
    if not path.exists() and not path.is_absolute() and (CHANGES_DIR / path).exists():
        path = CHANGES_DIR / path
    if not path.exists() and (CHANGES_DIR / f"{path.name}.json").exists():
        path = CHANGES_DIR / f"{path.name}.json"
    try:
        raw_bytes = path.read_bytes()
    except OSError as e:
        raise BullpenError(f"can't read the manifest {path.name}: {e.strerror}") from None
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise BullpenError(f"{path.name}: not JSON: {e}") from None
    m = parse(data, path.name)
    m.file, m.sha256 = path.name, hashlib.sha256(raw_bytes).hexdigest()
    if "name" not in data:
        m.name = path.stem
    return m


def check_games(m: Manifest, game_names: set[str]) -> list[str]:
    """Problems with the games a manifest names: a must_change in a game that isn't kept."""
    return [f"{m.file or m.name}: must_change {e.path!r} names the game {e.game!r}, which isn't in games/"
            for e in m.must_change if e.game and e.game not in game_names]


def games_for(m: Manifest, game_categories: dict[str, list[str]]) -> list[str] | None:
    """The games to play for a manifest's categories, or None for every game: when the manifest
    has none, or no game has categories yet."""
    if not m.categories or not any(game_categories.values()):
        return None
    want = set(m.categories)
    chosen = sorted(n for n, cats in game_categories.items() if want & set(cats))
    # A must_change's game is always played, so it can be seen
    chosen += sorted({e.game for e in m.must_change if e.game and e.game in game_categories} - set(chosen))
    return chosen


# ---- Sorting ----

def not_seen(manifest: Manifest, intended: list[tuple[str, str, str, str]], games_run: set[str]
             ) -> tuple[list[Entry], list[Entry]]:
    """(must_change entries no intended difference meets, ones whose game wasn't played).
    intended is (game, stream, path, kind) for each intended difference."""
    missing, skipped = [], []
    for e in manifest.must_change:
        if e.game and e.game not in games_run:
            skipped.append(e)
            continue
        if not any((e.game is None or e.game == g) and e.matches(s, p, k) for g, s, p, k in intended):
            missing.append(e)
    return missing, skipped
