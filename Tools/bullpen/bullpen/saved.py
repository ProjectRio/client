"""The base build's runs, kept so that compare needn't play a game again that can't have changed.

A run is used again only while everything that went into it is the same: the build, the disc, the Gecko
codes shipped with the build, pyrio, Bullpen's code that plays games, and the game's own inputs. The
answer key's rules and a game's expectations aren't part of that: they judge a run afterwards, saved or
not. A run that failed in any way is never saved.

They're in bullpen-saved/, a folder for each of the last builds used. Deleting it is always safe.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import uuid
from pathlib import Path

import pyrio

from . import games
from .client import _default_iso
from .digests import code_behind, digest, inputs_digest

SAVED = Path(__file__).resolve().parents[1] / "bullpen-saved"
BUILDS_KEPT = 3


def _play_code() -> list[str | Path]:
    """What decides how a game is played. Of the answer key that's only how it reads the game's log."""
    parts: list[str | Path] = []
    for f in code_behind("games"):
        text = f.read_text(encoding="utf-8")
        if f.name == "answer_key.py":
            text = text.partition("\n# ---- The rules ----")[0]
        parts += [f.name, text]
    package = Path(pyrio.__file__).parent
    for f in sorted(package.rglob("*.py")):
        parts += [f.relative_to(package).as_posix(), f]
    return parts


class SavedRuns:
    def __init__(self, binary: Path, root: Path = SAVED):
        self.binary, self.root = Path(binary), Path(root)
        iso = _default_iso().stat()
        codes = [f for f in [self.binary.parent / "Sys" / "GameSettings" / "GYQE01.ini"] if f.exists()]
        self.folder = self.root / digest(self.binary, *codes, *_play_code(), f"{iso.st_size} {iso.st_mtime_ns}")[:16]
        self.reused = self.played = 0
        self._lock = threading.Lock()
        self.folder.mkdir(parents=True, exist_ok=True)
        os.utime(self.folder)
        builds = sorted((f for f in self.root.iterdir() if f.is_dir()), key=lambda f: f.stat().st_mtime, reverse=True)
        for old in builds[BUILDS_KEPT:]:
            shutil.rmtree(old, ignore_errors=True)

    def record(self, game: games.Game, out_dir: Path, label: str) -> games.Run:
        """games.record, or a copy of the saved run in the same place."""
        run_dir, kept = Path(out_dir) / label, self.folder / f"{game.name}-{inputs_digest(game)[:16]}"
        if (kept / "run.json").exists():
            shutil.rmtree(run_dir, ignore_errors=True)
            shutil.copytree(kept / "run", run_dir)
            seconds = json.loads((kept / "run.json").read_text(encoding="utf-8"))["seconds"]
            with self._lock:
                self.reused += 1
            return games.Run(game.name, label, run_dir / "capture", run_dir / "user", seconds)
        run = games.record(game, self.binary, out_dir, label)
        with self._lock:
            self.played += 1
        if not (run.error or run.disk_problems or games.check_expectations(game, run.writes(), run.log())):
            self._save(run_dir, kept, run.seconds)
        return run

    def _save(self, run_dir: Path, kept: Path, seconds: float) -> None:
        partial = self.folder / f"partial-{uuid.uuid4().hex[:8]}"
        try:
            shutil.copytree(run_dir, partial / "run")
            (partial / "run.json").write_text(json.dumps({"seconds": seconds}), encoding="utf-8")
            partial.rename(kept)
        except OSError:   # no room, or another compare saved it first: the run itself is fine
            shutil.rmtree(partial, ignore_errors=True)
