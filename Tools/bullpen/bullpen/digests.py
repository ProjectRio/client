"""Digests of what a check depends on, so that its result can be used again while none of it changes."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from . import games


def digest(*parts: bytes | str | Path) -> str:
    """Of texts, and of files and folders by what's in them."""
    h = hashlib.sha256()
    for part in parts:
        if isinstance(part, Path):
            for f in sorted(p for p in part.rglob("*") if p.is_file()) if part.is_dir() else [part]:
                h.update(f.name.encode() + b"\0" + f.read_bytes())
        else:
            h.update(part.encode() if isinstance(part, str) else part)
        h.update(b"\0")
    return h.hexdigest()


def code_behind(*modules: str) -> list[Path]:
    """The package's files that modules import, themselves included. Follows the import lines, so it
    doesn't depend on what else is loaded."""
    package = Path(__file__).parent
    found: set[Path] = set()
    todo = [package / f"{m}.py" for m in modules]
    while todo:
        path = todo.pop()
        if path in found or not path.exists():
            continue
        found.add(path)
        for one, many in re.findall(r"^\s*from \.(\w*) import ([^\n]*)", path.read_text(encoding="utf-8"), re.M):
            todo += [package / f"{m}.py" for m in ([one] if one else re.findall(r"\w+", many))]
    return sorted(found)


def inputs_digest(game: games.Game) -> str:
    """Of what the game is played from. What it expects doesn't change a recording."""
    return digest(json.dumps([game.plan, game.pen]), *(f for f in (game.hud, game.folder / "codes.txt") if f.exists()))
