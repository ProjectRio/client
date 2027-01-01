"""Plays the kept games (Tools/bullpen/games) on two or more builds and reports every difference in
what the stat tracker writes: each stat file and quit file, every HUD write, and every payload it
would send to Rio Web, write by write, in order, down to the key order.

    python -m bullpen.compare --binary base=<old build> --binary new=<new build>

The first --binary is the base; each other build is compared with it. It exits 1 on any
difference, a game that no longer makes its play (its expectations), or a game that couldn't be
played, and 0 when every output matches or changes only as intended.

Beside the captures in --out it writes the report (report.py): report.html to read, report.md
to paste into a pull request, report.json, and bullpen-report.zip of the three to attach.

  --changes <manifest.json>   the changes the work means to make (changes.py): each difference is
                              intended or unexpected, and a must_change that doesn't happen fails
  --allow "<stream>:<path>"   accept an intended change, e.g. --allow "*:Format Version" for a new
                              top-level key in every output (patterns as in jsondiff.allowed)
  --strict                    also fail on whitespace-only changes to the text
  --ignore-frames             don't fail when a write lands on another frame
  --repeat 2                  play each game twice on each build: with one build, a check that
                              runs are deterministic, so a difference really is the build's
  --only <game>               just this game (repeatable)
  --all-games                 with --changes, every game; otherwise a manifest's categories choose
                              the games, once the games have categories
  --recheck                   compare the captures already in --out, without playing anything
  --fresh-base                play every game on the base too. Otherwise its earlier runs are used
                              again, as long as nothing that went into them has changed (saved.py)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import answer_key, capture, changes, games, jsondiff, report, situations
from .client import BullpenError
from .saved import SavedRuns


@dataclass
class Finding:
    stream: str
    message: str
    write: int | None = None   # index of the write in its stream, from 0
    # Where and what, for sorting it against a manifest (see changes.py) and for the report
    path: str = ""
    kind: str = ""
    base: object = None
    new: object = None
    event: int | None = None   # the Event Num it's in (situations.py), None for the whole game
    intended_by: str | None = None

    def describe(self) -> str:
        at = f" write {self.write}" if self.write is not None else ""
        return f"{self.stream}{at}: {self.message}"


@dataclass
class GameReport:
    name: str
    about: str
    seconds: dict[str, float] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)          # label: why it couldn't be played
    expectations: dict[str, list[str]] = field(default_factory=dict)  # label: failures
    run_problems: dict[str, list[str]] = field(default_factory=dict)  # label: problems within one run
    # label: where the stats are wrong by the answer key, but no more wrong than the base's
    known_wrong: dict[str, list[str]] = field(default_factory=dict)
    differences: dict[str, list[Finding]] = field(default_factory=dict)  # label: vs the base
    allowed: dict[str, list[Finding]] = field(default_factory=dict)
    notes: dict[str, list[Finding]] = field(default_factory=dict)  # formatting only, unless --strict
    writes: dict[str, int] = field(default_factory=dict)
    # The base run's events, for the report: {Event Num: tags} and {Event Num: summary}
    event_tags: dict[int, list[str]] = field(default_factory=dict)
    event_summary: dict[int, str] = field(default_factory=dict)
    categories: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (self.errors or any(self.expectations.values()) or any(self.run_problems.values())
                    or any(self.differences.values()))

    def to_json(self) -> dict:
        def f(d):
            return {k: [x.describe() for x in v] for k, v in d.items()}
        return {"about": self.about, "ok": self.ok, "seconds": self.seconds, "writes": self.writes,
                "errors": self.errors, "expectations": self.expectations,
                "run_problems": self.run_problems, "known_wrong": self.known_wrong, "differences": f(self.differences),
                "allowed": f(self.allowed), "notes": f(self.notes)}


@dataclass
class Options:
    allow: list[str] = field(default_factory=list)
    strict: bool = False
    ignore_frames: bool = False
    manifest: changes.Manifest = field(default_factory=changes.Manifest)

    @property
    def intent(self) -> changes.Manifest:
        """The manifest with the --allow patterns added."""
        return self.manifest.with_allow(self.allow)


# ---- Checks within one run ----

def run_problems(writes: list[capture.Write]) -> list[str]:
    """What's wrong inside one build's output, whatever the other build did: output that isn't
    JSON, a run-to-run field of the wrong form, or more than one game id (unless one game wrote its
    stat file before the next began)."""
    problems = []
    ids: dict[str, set[str]] = {}
    current: str | None = None
    over: set[str] = set()      # games whose stat file is written
    mixed = False
    for w in writes:
        value, error = jsondiff.parse(w.text)
        if error:
            problems.append(f"{w.stream} (seq {w.seq}): {error}")
            continue
        m = jsondiff.mask(value)
        problems += [f"{w.stream} (seq {w.seq}): {p}" for p in m.problems]
        for gid in m.game_ids:
            ids.setdefault(gid, set()).add(w.stream)
        named = capture.stat_name_game_id(w.name) if w.group == "stat" else None
        if named:
            ids.setdefault(named, set()).add(f"{w.stream} (file name)")
        here = set(m.game_ids) | ({named} if named else set())
        mixed |= len(here) > 1
        for gid in here:
            # A new game may start once the last one's file is written, and the last one is then done
            mixed |= current is not None and gid != current and (current not in over or gid in over)
            current = gid
        if named:
            over.add(named)
    if mixed:
        problems.append("outputs carry different game ids: " +
                        "; ".join(f"{gid} in {', '.join(sorted(s))}" for gid, s in sorted(ids.items())))
    return problems


# ---- Comparing two runs ----

def compare_writes(base: list[capture.Write], new: list[capture.Write], opts: Options,
                   game: str | None = None, locate: situations.Locator | None = None
                   ) -> tuple[list[Finding], list[Finding], list[Finding]]:
    """(unexpected differences, intended differences, formatting notes) between two builds' runs.
    A difference is intended when the manifest or an --allow pattern names it (changes.py)."""
    diffs: list[Finding] = []
    allowed: list[Finding] = []
    notes: list[Finding] = []
    bs, ns = capture.streams(base), capture.streams(new)
    intent = opts.intent
    if locate is None:
        locate = situations.Locator(base)

    def found(f: Finding) -> None:
        f.event = locate.event(f.stream, f.write, f.path)
        entry = intent.intended(f.stream, f.path, f.kind, game)
        if entry is not None:
            f.intended_by = entry.describe() if entry.source == "manifest" else f"--allow {entry.path}"
            allowed.append(f)
        else:
            diffs.append(f)

    # The streams' order of first appearance, e.g. whether the HUD comes before the ongoing post
    order_b = [s for s in dict.fromkeys(w.stream for w in base) if s in ns]
    order_n = [s for s in dict.fromkeys(w.stream for w in new) if s in bs]
    if order_b != order_n:
        found(Finding("(all)", f"outputs first written in another order\n      base: {order_b}\n"
                               f"      new:  {order_n}", path="(sequence)", kind="sequence",
                      base=order_b, new=order_n))
    # And the order of every write, as (stream, n-th write of it)
    def sequence(writes):
        seen: dict[str, int] = {}
        out = []
        for w in writes:
            out.append((w.stream, seen.get(w.stream, 0)))
            seen[w.stream] = seen.get(w.stream, 0) + 1
        return out
    seq_b, seq_n = sequence(base), sequence(new)
    if order_b == order_n and seq_b != seq_n and len(seq_b) == len(seq_n):
        i = next(i for i, (a, b) in enumerate(zip(seq_b, seq_n)) if a != b)
        found(Finding("(all)", f"writes interleave differently from write {i}: base wrote "
                               f"{seq_b[i][0]}, new wrote {seq_n[i][0]}", path="(sequence)",
                      kind="sequence", base=seq_b[i][0], new=seq_n[i][0]))

    for stream in dict.fromkeys(list(bs) + list(ns)):
        b, n = bs.get(stream, []), ns.get(stream, [])
        if not n:
            found(Finding(stream, f"never written by new (base wrote it {len(b)} time(s))",
                          path="(stream)", kind="stream", base=len(b), new=0))
            continue
        if not b:
            found(Finding(stream, f"only written by new ({len(n)} time(s))", path="(stream)",
                          kind="stream", base=0, new=len(n)))
            continue
        if len(b) != len(n):
            found(Finding(stream, f"written {len(b)} time(s) by base, {len(n)} by new",
                          path="(writes)", kind="writes", base=len(b), new=len(n)))
        for i, (wb, wn) in enumerate(zip(b, n)):
            if not opts.ignore_frames and wb.frame != wn.frame:
                found(Finding(stream, f"written on frame {wn.frame}, base on frame {wb.frame}", i,
                              path="(frame)", kind="frame", base=wb.frame, new=wn.frame))
            if wb.text == wn.text:
                continue
            vb, eb = jsondiff.parse(wb.text)
            vn, en = jsondiff.parse(wn.text)
            if eb or en:
                found(Finding(stream, f"text differs (base {eb or 'JSON'}, new {en or 'JSON'})", i,
                              path="(text)", kind="text"))
                continue
            mb, mn = jsondiff.mask(vb), jsondiff.mask(vn)
            differences = jsondiff.diff(mb.value, mn.value)
            for d in differences:
                found(Finding(stream, d.describe(), i, path=d.path, kind=d.kind,
                              base=jsondiff.plain(d.base), new=jsondiff.plain(d.new)))
            if not differences and jsondiff.masked_text(wb.text, mb) != jsondiff.masked_text(wn.text, mn):
                f = Finding(stream, "same JSON, different text (whitespace or number formatting)", i,
                            path="(text)", kind="text")
                if opts.strict:
                    found(f)
                else:
                    f.event = locate.event(f.stream, f.write, f.path)
                    notes.append(f)
    return diffs, allowed, notes


# ---- Running ----

def _labels(binaries: dict[str, Path], repeat: int) -> list[tuple[str, Path]]:
    out = []
    for label, binary in binaries.items():
        for r in range(repeat):
            out.append((label if r == 0 else f"{label}.{r + 1}", binary))
    return out


def game_categories(game: games.Game) -> list[str]:
    """A game's categories (game.json's "categories"), or [] if it has none yet."""
    cats = getattr(game, "categories", None)
    if cats is None and game.folder is not None:
        try:
            cats = json.loads((Path(game.folder) / "game.json").read_text(encoding="utf-8")).get("categories")
        except (OSError, ValueError):
            cats = None
    return list(cats or [])


def run_game(game: games.Game, labels: list[tuple[str, Path]], out_dir: Path, opts: Options,
             play: bool = True, saved: SavedRuns | None = None) -> GameReport:
    rep = GameReport(game.name, game.about,
                     categories=game_categories(game) or list(game.tracks))
    game_dir = out_dir / game.name
    if play:
        def record(label: str, binary: Path) -> games.Run:
            if saved and label == labels[0][0]:
                return saved.record(game, game_dir, label)
            return games.record(game, binary, game_dir, label)
        with ThreadPoolExecutor(len(labels)) as pool:
            runs = list(pool.map(lambda lb: record(*lb), labels))
    else:
        runs = [games.Run(game.name, label, game_dir / label / "capture", game_dir / label / "user")
                for label, _ in labels]
    writes = {}
    wrong: dict[str, list[str]] = {}
    for run in runs:
        rep.seconds[run.label] = run.seconds
        if run.error:
            rep.errors[run.label] = run.error
            continue
        w = run.writes()
        missed = games.check_expectations(game, w, run.log())
        # A mode that isn't recorded writes nothing, and its game says so. From any other game, nothing
        # means the capture didn't work
        if not w and (missed or not game.expect):
            rep.errors[run.label] = "nothing was captured"
            continue
        writes[run.label] = w
        rep.writes[run.label] = len(w)
        rep.expectations[run.label] = missed
        rep.run_problems[run.label] = run_problems(w) + run.disk_problems
        wrong[run.label] = [str(p) for p in answer_key.check_run(game_dir / run.label)]
    base_label = labels[0][0]
    for label, problems in wrong.items():
        known = problems if label == base_label else [p for p in problems if p in wrong.get(base_label, [])]
        rep.known_wrong[label] = known
        rep.run_problems[label] += [f"answer key: {p}" for p in problems if p not in known]
    if len(labels) > 1 and base_label in rep.run_problems:   # as for the answer key: the base may be what's wrong
        broken = [p for p in rep.run_problems[base_label] if ": not JSON: " in p]
        rep.known_wrong[base_label] = broken + rep.known_wrong[base_label]
        rep.run_problems[base_label] = [p for p in rep.run_problems[base_label] if p not in broken]
    if base_label in writes:
        locate, rep.event_tags, rep.event_summary = situations.for_run(writes[base_label])
        for label, w in writes.items():
            if label == base_label:
                continue
            d, a, n = compare_writes(writes[base_label], w, opts, game.name, locate)
            rep.differences[label], rep.allowed[label], rep.notes[label] = d, a, n
    return rep


def grouped(findings: list[Finding]) -> list[str]:
    """One line per difference, with the writes it's in: the same change usually repeats in
    every HUD write."""
    groups: dict[tuple[str, str], list[int | None]] = {}
    for f in findings:
        groups.setdefault((f.stream, f.message), []).append(f.write)
    lines = []
    for (stream, message), writes in groups.items():
        idx = [w for w in writes if w is not None]
        if not idx:
            lines.append(f"{stream}: {message}")
        elif len(idx) == 1:
            lines.append(f"{stream} write {idx[0]}: {message}")
        else:
            lines.append(f"{stream} writes {_ranges(idx)}: {message}")
    return lines


def _ranges(nums: list[int]) -> str:
    nums = sorted(set(nums))
    out, start = [], nums[0]
    for a, b in zip(nums, nums[1:] + [None]):
        if b != a + 1:
            out.append(f"{start}" if start == a else f"{start}-{a}")
            start = b
    return ", ".join(out)


def print_report(rep: GameReport, base_label: str) -> None:
    status = "ok" if rep.ok else "FAIL"
    times = ", ".join(f"{k} {v}s" for k, v in rep.seconds.items())
    print(f"[{status}] {rep.name}: {rep.about} ({times})", flush=True)
    for label, err in rep.errors.items():
        print(f"    {label}: couldn't play the game: {err}")
    for label, fails in rep.expectations.items():
        for f in fails:
            print(f"    {label}: expectation failed: {f}")
    for label, probs in rep.run_problems.items():
        for p in probs:
            print(f"    {label}: {p}")
    for label, probs in rep.known_wrong.items():
        for p in probs:
            print(f"    {label}: wrong by the answer key{'' if label == base_label else ', as in ' + base_label}: {p}")
    for label, diffs in rep.differences.items():
        lines = grouped(diffs)
        for line in lines[:40]:
            print(f"    {label} vs {base_label}: {line}")
        if len(lines) > 40:
            print(f"    ... and {len(lines) - 40} more (see report.json)")
    for label, allowed in rep.allowed.items():
        if allowed:
            print(f"    {label}: {len(allowed)} intended difference(s)")
    for label, notes in rep.notes.items():
        if notes:
            print(f"    {label}: {len(notes)} write(s) differ only in formatting (fails with --strict)")


def run(binaries: dict[str, Path], out_dir: Path, only: list[str] | None = None,
        opts: Options | None = None, repeat: int = 1, jobs: int | None = None,
        play: bool = True, games_dir: Path = games.GAMES_DIR,
        command: list[str] | None = None, selection: str | None = None, fresh_base: bool = False
        ) -> tuple[dict[str, GameReport], dict]:
    """Plays (or rechecks) the games and writes the report (report.py). Returns each game's
    report and the run's report data, whose verdict says whether it passed."""
    started = time.time()
    opts = opts or Options()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    labels = _labels(binaries, repeat)
    todo = games.load_all(games_dir, only)
    if not todo:
        raise BullpenError(f"no games in {games_dir}")
    available = len(games.load_all(games_dir))
    # Each emulator is single core: run several games at once, each on every build at the same time
    jobs = jobs or max(1, (os.cpu_count() or 2) // (2 * len(labels)))
    reports: dict[str, GameReport] = {}
    # --repeat asks whether runs are the same each time, so it has to play them
    saved = SavedRuns(labels[0][1]) if play and repeat == 1 and not fresh_base else None
    with ThreadPoolExecutor(jobs) as pool:
        for rep in pool.map(lambda g: run_game(g, labels, out_dir, opts, play, saved), todo):
            print_report(rep, labels[0][0])
            reports[rep.name] = rep
    data = report.build(reports, labels, opts, out_dir=out_dir, games_dir=Path(games_dir),
                        games_available=available, only=only, selection=selection,
                        seconds=time.time() - started,
                        command=command or ["python", "-m", "bullpen.compare"], played=play,
                        base_reused=saved.reused if saved else 0)
    paths = report.write(data, out_dir)
    bad = [r.name for r in reports.values() if not r.ok]
    v = data["verdict"]
    print(f"\n{len(reports) - len(bad)} of {len(reports)} games have no unexpected differences"
          + (f"; failing: {', '.join(bad)}" if bad else "") + ".")
    for line in v["why"]:
        print(f"  {line}")
    if saved:
        print(f"Base build: {saved.reused} games reused from earlier runs, {saved.played} played now "
              "(--fresh-base plays them all)")
    print(f"Verdict: {v['level']}" + (f" ({v['partial']})" if v["partial"] else ""))
    print(f"Report: {paths['report.html']} (attach {paths['bullpen-report.zip'].name}, "
          f"paste {paths['report.md'].name} into the PR)")
    return reports, data


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--binary", action="append", required=True,
                    help="label=path to a dolphin-emu-nogui build; the first is the base")
    ap.add_argument("--out", type=Path, default=Path("bullpen-compare"))
    ap.add_argument("--games", type=Path, default=games.GAMES_DIR)
    ap.add_argument("--only", action="append")
    ap.add_argument("--allow", action="append", default=[])
    ap.add_argument("--changes", type=Path, help="a change manifest (changes.py) of the intended changes")
    ap.add_argument("--all-games", action="store_true",
                    help="with --changes, play every game, not just the manifest's categories")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--ignore-frames", action="store_true")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--jobs", type=int, help="games played at once (default: half the cores / builds)")
    ap.add_argument("--recheck", action="store_true")
    ap.add_argument("--fresh-base", action="store_true",
                    help="play every game on the base build, without its saved runs")
    a = ap.parse_args(argv)
    binaries = {}
    for b in a.binary:
        label, sep, path = b.partition("=")
        if not sep:
            label, path = f"build{len(binaries) + 1}", b
        if label in binaries:
            ap.error(f"two builds labelled {label}")
        binaries[label] = Path(path)
    if len(binaries) * a.repeat < 2:
        ap.error("give two builds, or one with --repeat 2")
    try:
        manifest = changes.load(a.changes) if a.changes else changes.Manifest()
    except (BullpenError, OSError) as e:
        ap.error(f"--changes: {e}")
    try:
        kept = games.load_all(a.games)
    except BullpenError as e:
        ap.error(str(e))
    problems = changes.check_games(manifest, {g.name for g in kept})
    if problems:
        ap.error("\n".join(problems))
    only, selection = a.only, None
    if a.changes and not a.only and not a.all_games and manifest.categories:
        only = changes.games_for(manifest, {g.name: game_categories(g) for g in kept})
        if only is None:
            print("The manifest's categories choose no games (no game has categories yet), "
                  "so every game is played.")
        else:
            selection = f"the manifest's categories: {', '.join(manifest.categories)}"
            print(f"Playing the {len(only)} games in the manifest's categories "
                  f"({', '.join(manifest.categories)}); --all-games plays every game.")
    opts = Options(allow=a.allow, strict=a.strict, ignore_frames=a.ignore_frames, manifest=manifest)
    command = ["python", "-m", "bullpen.compare", *(sys.argv[1:] if argv is None else argv)]
    _, data = run(binaries, a.out, only, opts, a.repeat, a.jobs, play=not a.recheck,
                  games_dir=a.games, command=command, selection=selection, fresh_base=a.fresh_base)
    return 0 if data["verdict"]["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
