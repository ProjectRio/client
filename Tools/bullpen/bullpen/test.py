"""Every test of the stat tracker and Bullpen with one command, playing only what a change needs.

    python -m bullpen.test                    build, then test whatever changed since it last passed
    python -m bullpen.test --quick            only what takes seconds: unit tests and tracker replay
    python -m bullpen.test --all              everything again, and the slower checks of Bullpen itself
    python -m bullpen.test --base <build>     also list every difference from another build (compare.py)
    python -m bullpen.test --random 5         also five minutes of random play
    python -m bullpen.test --only <game>      just this game (repeatable)

The stages, in order. A stage that fails doesn't stop the others, except that a failed build does:

  build         ninja, in the build folder the binary is in
  unit tests    tests/
  replay        the tracker over every kept game's recording, with no game running. It fails if the
                tracker writes anything it didn't before. If you meant the change, --accept takes
                what it writes now as right, unless the answer key says it's wrong
  games         every kept game from boot to stat file: its play happens, and its stats agree with
                each other and with the game's own (answer_key.py)
  client        the client uploads two games it plays itself to a Rio Web on this machine
  upload        every kept game's upload, stored by that Rio Web and read back with pyrio
  snapshots     games gone back to and played again come out the same
  control       looks, movies, luck, the search and the training environment do what they say
                (control_check.py)
  golf          netplay in Auto Golf Mode between two clients a ping apart (golf_check.py)
  drawing       (--all) games are right too when the emulator doesn't skip the drawing. Not the same
                byte for byte: the game's luck depends on its timing, which drawing changes
  random        (--random) random plays against the answer key

A bug the team knows about is listed in its game's game.json, and doesn't fail. Fixing it does, until
its entry is taken out.

What passed is remembered by everything that went into it: the build, the disc, Bullpen's own code and
the game's files. So after an edit to one game only that game is played, and after a new build all of
them are. Runs are kept in bullpen-test/, where a failed game's files can be read.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import answer_key, capture, compare, control_check, games, golf_check, replay, snapshot_check
from .client import BullpenError, _default_binary, _default_iso
from .fork import default_workers

HERE = Path(__file__).resolve().parents[1]
OUT = HERE / "bullpen-test"
# Games to draw in full, one of each sort
DRAWN = ("roster_09", "stolen_base", "pickoff_out", "pause_mid_at_bat", "quit_home_batting", "netplay_game")


@dataclass
class Stage:
    name: str
    summary: str = ""
    problems: dict[str, list[str]] = field(default_factory=dict)   # what failed: why
    known: dict[str, list[str]] = field(default_factory=dict)
    skipped: str = ""
    seconds: float = 0.0


# ---- What passed before ----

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


class Memory:
    """What passed, and the digest of everything that went into it."""

    def __init__(self, path: Path, forget: bool):
        self.path, self.lock = path, threading.Lock()
        self.data = json.loads(path.read_text()) if path.exists() else {}
        self.forget = forget

    def passed(self, name: str, key: str) -> bool:
        return not self.forget and self.data.get(name, {}).get("key") == key

    def games(self) -> set[str]:
        return {name.removeprefix("game ") for name in self.data if name.startswith("game ")}

    def seconds(self, name: str) -> float:
        return self.data.get(name, {}).get("seconds", 0.0)

    def save(self, name: str, key: str | None, seconds: float = 0.0, known: list[str] = ()) -> None:
        with self.lock:
            self.data[name] = {"key": key, "seconds": round(seconds, 1), "known": list(known)}
            self._write()

    def drop(self, name: str) -> None:
        with self.lock:
            self.data.pop(name, None)
            self._write()

    def _write(self) -> None:
        partial = self.path.with_suffix(".new")
        partial.write_text(json.dumps(self.data, indent=1))
        partial.replace(self.path)


# ---- Stages ----

class Tester:
    def __init__(self, binary: Path, out: Path, kept: list[games.Game], *, whole: bool, forget: bool = False,
                 accept: bool = False, jobs: int | None = None):
        self.binary, self.out, self.kept, self.whole, self.accept = Path(binary), Path(out), kept, whole, accept
        self.jobs = jobs or default_workers()
        out.mkdir(parents=True, exist_ok=True)
        self.memory = Memory(out / "passed.json", forget)

    @functools.cached_property
    def build_key(self) -> str:
        iso = _default_iso().stat()
        return digest(self.binary, f"{iso.st_size} {iso.st_mtime_ns}")

    def game_key(self, game: games.Game) -> str:
        return digest(self.build_key, self._play_code, game.folder)

    @functools.cached_property
    def _play_code(self) -> str:
        return digest(*code_behind("games", "inventory"), HERE / "inventory.json")

    # Unit tests

    def unit(self) -> Stage:
        s = Stage("unit tests")
        done = subprocess.run([sys.executable, "-m", "unittest", "discover", str(HERE / "tests")], cwd=HERE,
                              capture_output=True, text=True)
        ran = re.search(r"Ran (\d+) tests?", done.stderr)
        s.summary = f"{ran[1] if ran else 'no'} tests"
        if done.returncode or not ran:
            s.problems["tests/"] = [line for line in done.stderr.splitlines()
                                    if line.startswith(("ERROR", "FAIL", "AssertionError"))][:12] \
                or done.stderr.splitlines()[-6:]
        return s

    # Replay

    def _recording(self, game: games.Game) -> Path:
        return replay.RECORDINGS / game.name

    def _recorded(self, game: games.Game) -> bool:
        """Whether the game's recording is of the game as it is now."""
        made = self._recording(game) / "game.sha"
        return made.exists() and made.read_text() == inputs_digest(game)

    def replay(self) -> Stage:
        s = Stage("replay")
        todo = [g for g in self.kept if self._recorded(g)]
        if not todo:
            s.skipped = "nothing recorded yet; playing the games records them"
            return s
        stale, accepted = [], []
        with tempfile.TemporaryDirectory(prefix="bullpen-replay-") as tmp:
            for r in replay.check_all(self.binary, replay.RECORDINGS, Path(tmp), only=[g.name for g in todo]):
                folder = replay.RECORDINGS / r.name
                if any("the recording doesn't have" in p for p in r.problems):
                    (folder / "game.sha").unlink()      # the tracker reads more now, so record it again
                    stale.append(r.name)
                elif r.problems and self.accept and not r.wrong:
                    new = Path(tmp) / r.name / "capture"
                    if new.is_dir():
                        shutil.rmtree(folder / "capture")
                        shutil.copytree(new, folder / "capture")
                        accepted.append(r.name)
                elif r.problems:
                    s.problems[r.name] = r.problems
        s.summary = f"{len(todo) - len(s.problems) - len(stale) - len(accepted)} of {len(todo)} recordings the same"
        if accepted:
            s.summary += f", {len(accepted)} accepted"
        if stale:
            s.summary += f", {len(stale)} to record again (the tracker reads more now)"
        if s.problems and not self.accept:
            s.summary += "; if the difference is meant, run again with --accept"
        return s

    # Games

    def _play(self, game: games.Game) -> tuple[list[str], list[str]]:
        """Play a game and judge it: (problems, known bugs seen)."""
        folder = self.out / game.name
        fresh = None if self._recorded(game) or not recordable(game) else folder / "tracker.rec"
        folder.mkdir(parents=True, exist_ok=True)
        run = games.record(game, self.binary, folder, "now", recording=fresh)
        if run.error:
            return [run.error], []
        problems, known = judge(game, run, folder / "now")
        if fresh and not problems:
            self._keep_recording(game, folder, fresh)
        return problems, known

    def _keep_recording(self, game: games.Game, folder: Path, recording: Path) -> None:
        kept = self._recording(game)
        shutil.rmtree(kept, ignore_errors=True)
        kept.mkdir(parents=True)
        shutil.move(recording, kept / "tracker.rec")
        shutil.copytree(folder / "now" / "capture", kept / "capture")
        for name, source in (("hud.json", game.hud), ("game_log.json", folder / "now" / "game_log.json")):
            if source.exists():
                shutil.copy(source, kept / name)
        (kept / "game.sha").write_text(inputs_digest(game))

    def games(self) -> Stage:
        s = Stage("games")
        keys = {g.name: self.game_key(g) for g in self.kept}
        gone = self.memory.games() - {g.name for g in games.load_all()}
        for name in gone:   # renamed or deleted: its results would still count toward coverage
            shutil.rmtree(self.out / name, ignore_errors=True)
            self.memory.drop(f"game {name}")
        todo = [g for g in self.kept if not self.memory.passed(f"game {g.name}", keys[g.name])]
        # The longest first, so none is left running alone at the end
        todo.sort(key=lambda g: -self.memory.seconds(f"game {g.name}"))

        def one(game: games.Game) -> None:
            started = time.time()
            problems, known = self._play(game)
            if problems:
                s.problems[game.name] = problems + [f"its files are in {self.out / game.name / 'now'}"]
            self.memory.save(f"game {game.name}", None if problems else keys[game.name], time.time() - started, known)
        with ThreadPoolExecutor(self.jobs) as pool:
            list(pool.map(one, todo))
        for g in self.kept:
            if known := self.memory.data.get(f"game {g.name}", {}).get("known"):
                s.known[g.name] = known
        s.summary = f"{len(self.kept) - len(s.problems)} of {len(self.kept)} right"
        if len(todo) < len(self.kept):
            s.summary += f" ({len(todo)} played, {len(self.kept) - len(todo)} unchanged since they passed)"
        return s

    # Rio Web

    def client(self, web, web_key: str) -> Stage:
        from . import upload
        s = Stage("client")
        key = digest(self.build_key, web_key, *code_behind("upload"))
        if self.memory.passed("client", key):
            s.summary = "unchanged since it passed"
            return s
        folder = self.out / "client"
        shutil.rmtree(folder, ignore_errors=True)
        found = upload.check_client(web, folder, self.binary)
        s.problems = {name: p for name, p in found.items() if p}
        s.summary = f"{len(found) - len(s.problems)} of {len(found)} uploads right"
        self.memory.save("client", None if s.problems else key)
        return s

    def upload(self, web, web_key: str, failed: set[str]) -> Stage:
        from . import upload
        s = Stage("upload")
        runs = {g.name: capture.load(self.out / g.name / "now" / "capture") for g in self.kept if g.name not in failed}
        name = "upload" if self.whole else "upload " + " ".join(sorted(runs))
        # What the site is sent, times aside, and what decides if it's right
        sent = [json.dumps(jsonable(upload.upload_body(w, web)), sort_keys=True) for _, w in sorted(runs.items())]
        key = digest(web_key, *sent, *code_behind("upload"), *(g.folder / "game.json" for g in self.kept))
        if self.memory.passed(name, key):
            s.summary = "the uploads are the same as when they passed"
            s.known = self.memory.data[name]["known"][0]
            return s
        results = upload.sort_known(upload.send_runs(web, runs), self.kept)
        s.problems = {n: p for n, (p, _) in results.items() if p}
        s.known = {n: k for n, (_, k) in results.items() if k}
        s.summary = f"{len(results) - len(s.problems)} of {len(results)} right"
        self.memory.save(name, None if s.problems else key, known=[s.known])
        return s

    # Bullpen itself

    def snapshots(self) -> Stage:
        s = Stage("snapshots")
        key = digest(self.build_key, self._play_code, *code_behind("snapshot_check"))
        if self.memory.passed("snapshots", key):
            s.summary = "unchanged since it passed"
            return s
        names = [g for g in self.kept if g.name in snapshot_check.DEFAULT_GAMES]
        with ThreadPoolExecutor(2) as pool:
            found = pool.map(lambda g: snapshot_check.check(g, self.binary, self.out / "snapshots")[0], names)
            s.problems = {g.name: p for g, p in zip(names, found) if p}
        s.summary = f"{len(names) - len(s.problems)} of {len(names)} games the same each time"
        self.memory.save("snapshots", None if s.problems else key)
        return s

    def control(self) -> Stage:
        s = Stage("control")
        key = digest(self.build_key, *code_behind("control_check"))
        if self.memory.passed("control", key):
            s.summary = "unchanged since it passed"
            return s
        with ThreadPoolExecutor(2) as pool:
            found = dict(zip(control_check.CHECKS, pool.map(lambda n: control_check.check(n, self.binary), control_check.CHECKS)))
        s.problems = {name: p for name, p in found.items() if p}
        s.summary = f"{len(found) - len(s.problems)} of {len(found)} right"
        self.memory.save("control", None if s.problems else key)
        return s

    def golf(self) -> Stage:
        s = Stage("golf")
        key = digest(self.build_key, *code_behind("golf_check", "lag"))
        if self.memory.passed("golf", key):
            s.summary = "unchanged since it passed"
            s.known = self.memory.data["golf"]["known"][0]
            return s
        found = golf_check.check_all(self.binary, self.out / "golf")
        s.problems = {name: p for name, (p, _) in found.items() if p}
        s.known = {name: k for name, (_, k) in found.items() if k}
        s.summary = f"{len(found) - len(s.problems)} of {len(found)} right"
        self.memory.save("golf", None if s.problems else key, known=[s.known])
        return s

    def drawing(self) -> Stage:
        s = Stage("drawing")
        some = [g for g in self.kept if g.name in DRAWN]

        def one(game: games.Game) -> list[str]:
            drawn = games.record(replace(game, pen={**game.pen, "draw": True}), self.binary, self.out / game.name, "drawn")
            if drawn.error:
                return [drawn.error]
            return judge(game, drawn, self.out / game.name / "drawn")[0]
        with ThreadPoolExecutor(self.jobs) as pool:
            s.problems = {g.name: p for g, p in zip(some, pool.map(one, some)) if p}
        s.summary = f"{len(some) - len(s.problems)} of {len(some)} games right drawn in full"
        return s

    def base(self, build: Path) -> Stage:
        """Differences from another build, in full, in a report (compare.py)."""
        s = Stage("compare")
        with ThreadPoolExecutor(self.jobs) as pool:
            list(pool.map(lambda g: games.record(g, build, self.out / g.name, "base"), self.kept))
        with open(self.out / "compare.txt", "w") as text:
            stdout, sys.stdout = sys.stdout, text
            try:
                reports, _ = compare.run({"base": build, "now": self.binary}, self.out,
                                         [g.name for g in self.kept], play=False)
            finally:
                sys.stdout = stdout
        s.problems = {r.name: [*r.errors.values(), *(line for fs in r.differences.values() for line in compare.grouped(fs)),
                               *(p for ps in (*r.expectations.values(), *r.run_problems.values()) for p in ps)]
                      for r in reports.values() if not r.ok}
        s.summary = (f"{len(reports) - len(s.problems)} of {len(reports)} games the same as the base build "
                     f"(report: {self.out / 'report.html'})")
        return s

    def random(self, minutes: float, seed: int | None) -> Stage:
        from . import explore
        s = Stage("random")
        seed = seed if seed is not None else int(time.time())
        every = games.load_all()
        tries = []
        # One and two pitches at a time, in turn
        for steps in (1, 2):
            tries += explore.explore(10 ** 9, seed, steps, binary=self.binary, minutes=minutes / 2)
        with open(self.out / f"tries-{seed}.jsonl", "w", encoding="utf-8") as f:
            f.writelines(json.dumps(vars(t)) + "\n" for t in tries)
        for t in tries:
            for p in t.problems:
                if about := games.explained(p, every):
                    s.known.setdefault(about, []).append(p)
                else:
                    s.problems.setdefault(p, []).append(f"{json.dumps(t.situation)} {json.dumps(t.plan)}")
        s.known = {about: [f"in {len(ps)} plays"] for about, ps in s.known.items()}
        s.summary = f"{len(tries)} random tries, seed {seed}"
        if s.problems:
            s.summary += (f"; python -m bullpen.shrink {self.out / f'tries-{seed}.jsonl'} makes them small and "
                          "keeps them as games")
        return s


def judge(game: games.Game, run, folder: Path) -> tuple[list[str], list[str]]:
    """What's wrong with a game that was played, and the known bugs seen in it."""
    writes = run.writes()
    problems = games.check_expectations(game, writes, run.log()) + run.disk_problems + compare.run_problems(writes)
    new, known = games.known_problems(game, [(p.rule, p.message if p.event is None else f"event {p.event}: {p.message}")
                                             for p in answer_key.check_run(folder)]
                                      + games.wrong_events(game, writes))
    return problems + new, known


def inputs_digest(game: games.Game) -> str:
    """Of what the game is played from. What it expects doesn't change a recording."""
    return digest(json.dumps([game.plan, game.pen]), *(f for f in (game.hud, game.folder / "codes.txt") if f.exists()))


def recordable(game: games.Game) -> bool:
    """Whether replay.py can stand in for the game: not two emulators, nor one that crashes."""
    return not game.pen.get("netplay") and not any(s.get("do") == "stop" for s in game.plan)


def jsonable(body: dict | None) -> dict | None:
    """An upload without what changes from run to run."""
    return body and {k: v for k, v in body.items() if not k.startswith(("Date", "GameID")) and not k.endswith("Player")}


def build(binary: Path) -> Stage:
    s = Stage("build")
    folder = next((p for p in Path(binary).resolve().parents if (p / "build.ninja").exists()), None)
    if folder is None or not shutil.which("ninja"):
        s.skipped = "no ninja build folder around the binary, so it's tested as it is"
        return s
    done = subprocess.run(["ninja", "-C", str(folder), "dolphin-nogui"], capture_output=True, text=True)
    s.summary = "built" if "Linking" in done.stdout else "up to date"
    if done.returncode:
        s.problems["ninja"] = [line for line in done.stdout.splitlines() if "error" in line][:12] \
            or done.stdout.splitlines()[-8:]
    return s


# ---- Command ----

def show(s: Stage) -> None:
    word = "FAIL" if s.problems else "skip" if s.skipped else "ok"
    print(f"{word:4}  {s.name:11} {s.skipped or s.summary}  ({s.seconds:.1f} s)", flush=True)
    for name, problems in list(s.problems.items())[:20]:
        print(f"        {name}")
        for p in problems[:8]:
            print(f"          {p[:240]}")
        if len(problems) > 8:
            print(f"          and {len(problems) - 8} more")
    if len(s.problems) > 20:
        print(f"        and {len(s.problems) - 20} more")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bullpen.test", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--binary", type=Path, help="test this build, without building first")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--only", action="append", metavar="GAME")
    ap.add_argument("--accept", action="store_true")
    ap.add_argument("--base", type=Path, metavar="BUILD")
    ap.add_argument("--random", type=float, metavar="MINUTES")
    ap.add_argument("--seed", type=int)
    ap.add_argument("--no-web", action="store_true")
    ap.add_argument("--jobs", type=int)
    ap.add_argument("--out", type=Path, default=OUT)
    a = ap.parse_args(argv)
    started = time.time()
    stages: list[Stage] = []

    def run(what, *args) -> Stage:
        began = time.time()
        try:
            s = what(*args)
        except BullpenError as e:
            s = Stage(what.__name__, problems={"it couldn't run": [str(e)]})
        s.seconds = time.time() - began
        stages.append(s)
        show(s)
        return s

    def finish() -> int:
        bugs = sorted({about for s in stages for name, abouts in s.known.items()
                       for about in ([name] if s.name == "random" else abouts)})
        if bugs:
            print("\nKnown bugs seen:")
            print("\n".join(f"  {b}" for b in bugs))
        failed = [s.name for s in stages if s.problems]
        left_out = [s.name for s in stages if s.skipped]
        print(f"\n{'FAIL: ' + ', '.join(failed) if failed else 'PASS'} in {time.time() - started:.0f} s"
              + (f" (skipped: {', '.join(left_out)})" if left_out else ""))
        return 1 if failed else 0

    binary = a.binary or _default_binary()
    if a.binary is None and run(build, binary).problems:
        return finish()
    t = Tester(binary, a.out.resolve(), games.load_all(only=a.only), whole=not a.only, forget=a.all, accept=a.accept,
               jobs=a.jobs)
    run(t.unit)
    run(t.replay)
    if a.quick:
        return finish()

    from .rio_web import LocalRioWeb
    missing = "--no-web" if a.no_web else LocalRioWeb.missing()
    with ThreadPoolExecutor(3) as side:
        # The client's games and the snapshot check run beside the kept games
        web = None
        jobs: list[Future] = []
        try:
            if missing:
                stages.append(Stage("client, upload", skipped=missing))
                show(stages[-1])
            else:
                web = LocalRioWeb()
                web.__enter__()
                web_key = web.digest()
                if a.all or not a.only:
                    jobs.append(side.submit(run, t.client, web, web_key))
            if not a.only:
                jobs.append(side.submit(run, t.snapshots))
            played = run(t.games)
            if not a.only:      # with the computer to itself: the search starts emulators of its own
                run(t.control)
                run(t.golf)
            for job in jobs:
                job.result()
            if web:
                run(t.upload, web, web_key, set(played.problems))
        finally:
            if web:
                web.close()
    if a.all:
        run(t.drawing)
    if a.base:
        run(t.base, a.base)
    if a.random:
        run(t.random, a.random, a.seed)
    return finish()


if __name__ == "__main__":
    sys.exit(main())
