"""Reads what a Bullpen started with capture=<dir> (--bullpen-capture) kept of the stat tracker's output.

The emulator copies every output into the folder as it's written:
  hud   each write of hud.json and decoded.hud.json (two per event: "<n>a" at the pitch, "<n>b"
        after the play)
  stat  the stat files at the end of the game (encoded and decoded), and the quit. files
  web   the payloads for Rio Web: populate_db at the end, ongoing_post and ongoing_update during
        the game. Bullpen builds them for every game, though it never sends them
index.jsonl lists the writes in order, with the frame each happened on.

A stream is one output's writes in order, e.g. ("hud", "decoded.hud.json"). A stat file's name
holds the time and the game's id, so its stream name has those replaced, as below.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

# <prefix><YYYYmmddTHHMMSS>_<away>-Vs-<home>_<game id>.json, prefix "", "decoded.", or "quit."
# or "crash." with or without "decode."
_STAT_NAME = re.compile(r"^(?P<prefix>(?:quit\.|crash\.)?(?:decoded?\.)?)(?P<time>\d{8}T\d{6})_"
                        r"(?P<players>.+)_(?P<game_id>[0-9a-f]+)\.json$")


@dataclass
class Write:
    seq: int
    frame: int
    group: str      # hud, stat or web
    name: str       # the file's name, or the web payload's kind
    text: str

    @property
    def stream(self) -> str:
        return f"{self.group}/{stream_name(self.group, self.name)}"


def _read(path: Path) -> str:
    # Bytes as written: read_text would turn \r\n into \n and hide a change of line endings
    return Path(path).read_bytes().decode("utf-8", errors="replace")


def stream_name(group: str, name: str) -> str:
    """The name without what changes from run to run (a stat file's time and game id)."""
    if group == "stat":
        m = _STAT_NAME.match(name)
        if m:
            return f"{m['prefix']}<time>_{m['players']}_<GameID>.json"
    return name


def stat_name_game_id(name: str) -> str | None:
    m = _STAT_NAME.match(name)
    return m["game_id"] if m else None


def load(capture_dir: Path) -> list[Write]:
    capture_dir = Path(capture_dir)
    index = capture_dir / "index.jsonl"
    if not index.exists():
        return []
    writes = []
    for line in index.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        entry = json.loads(line)
        text = _read(capture_dir / entry["file"])
        writes.append(Write(int(entry["seq"]), int(entry["frame"]), entry["group"], entry["name"], text))
    writes.sort(key=lambda w: w.seq)
    return writes


def streams(writes: list[Write]) -> dict[str, list[Write]]:
    out: dict[str, list[Write]] = {}
    for w in writes:
        out.setdefault(w.stream, []).append(w)
    return out


def check_against_disk(writes: list[Write], user_dir: Path) -> list[str]:
    """The last write captured of each file has to be what's on disk. A file that differs, or
    one on disk that was never captured, means the tracker wrote it some way other than
    File::WriteStringToFile, which capture doesn't see."""
    user_dir = Path(user_dir)
    folders = {"hud": user_dir / "HUDFiles", "stat": user_dir / "StatFiles" / "MarioSuperstarBaseball"}
    last: dict[tuple[str, str], Write] = {}
    for w in writes:
        if w.group in folders:
            last[(w.group, w.name)] = w
    problems = []
    for group, folder in folders.items():
        if not folder.exists():
            continue
        for path in sorted(folder.glob("*.json")):
            w = last.get((group, path.name))
            if w is None:
                problems.append(f"{group}/{path.name} is on disk but was never captured")
            elif _read(path) != w.text:
                problems.append(f"{group}/{path.name} on disk differs from its last captured write")
    return problems
