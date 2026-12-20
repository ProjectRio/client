"""Plays the kept games (Tools/bullpen/games) on two or more builds and reports every difference in
what the stat tracker writes: each stat file and quit file, every HUD write, and every payload it
would send to Rio Web, write by write, in order, down to the key order.

    python -m bullpen.compare --binary base=<old build> --binary new=<new build>

The first --binary is the base; each other build is compared with it. It exits 1 on any
difference, a game that no longer makes its play (its expectations), or a game that couldn't be
played, and 0 when every output matches.

  --allow "<stream>:<path>"   accept an intended change, e.g. --allow "*:Format Version" for a new
                              top-level key in every output (patterns as in jsondiff.allowed)
  --strict                    also fail on whitespace-only changes to the text
  --ignore-frames             don't fail when a write lands on another frame
  --repeat 2                  play each game twice on each build: with one build, a check that
                              runs are deterministic, so a difference really is the build's
  --only <game>               just this game (repeatable)
  --recheck                   compare the captures already in --out, without playing anything
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import capture, games, jsondiff
from .client import BullpenError


@dataclass
class Finding:
    stream: str
    message: str
    write: int | None = None   # index of the write in its stream, from 0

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
    differences: dict[str, list[Finding]] = field(default_factory=dict)  # label: vs the base
    allowed: dict[str, list[Finding]] = field(default_factory=dict)
    notes: dict[str, list[Finding]] = field(default_factory=dict)  # formatting only, unless --strict
    writes: dict[str, int] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not (self.errors or any(self.expectations.values()) or any(self.run_problems.values())
                    or any(self.differences.values()))

    def to_json(self) -> dict:
        def f(d):
            return {k: [x.describe() for x in v] for k, v in d.items()}
        return {"about": self.about, "ok": self.ok, "seconds": self.seconds, "writes": self.writes,
                "errors": self.errors, "expectations": self.expectations,
                "run_problems": self.run_problems, "differences": f(self.differences),
                "allowed": f(self.allowed), "notes": f(self.notes)}


@dataclass
class Options:
    allow: list[str] = field(default_factory=list)
    strict: bool = False
    ignore_frames: bool = False


# ---- Checks within one run ----

def run_problems(writes: list[capture.Write]) -> list[str]:
    """What's wrong inside one build's output, whatever the other build did: output that isn't
    JSON, a run-to-run field of the wrong form, or more than one game id."""
    problems = []
    ids: dict[str, set[str]] = {}
    for w in writes:
        value, error = jsondiff.parse(w.text)
        if error:
            problems.append(f"{w.stream} (seq {w.seq}): {error}")
            continue
        m = jsondiff.mask(value)
        problems += [f"{w.stream} (seq {w.seq}): {p}" for p in m.problems]
        for gid in m.game_ids:
            ids.setdefault(gid, set()).add(w.stream)
        if w.group == "stat":
            gid = capture.stat_name_game_id(w.name)
            if gid:
                ids.setdefault(gid, set()).add(f"{w.stream} (file name)")
    if len(ids) > 1:
        problems.append("outputs carry different game ids: " +
                        "; ".join(f"{gid} in {', '.join(sorted(s))}" for gid, s in sorted(ids.items())))
    return problems


# ---- Comparing two runs ----

def compare_writes(base: list[capture.Write], new: list[capture.Write], opts: Options
                   ) -> tuple[list[Finding], list[Finding], list[Finding]]:
    """(differences, allowed differences, formatting notes) between two builds' runs."""
    diffs: list[Finding] = []
    allowed: list[Finding] = []
    notes: list[Finding] = []
    bs, ns = capture.streams(base), capture.streams(new)

    # The streams' order of first appearance, e.g. whether the HUD comes before the ongoing post
    order_b = [s for s in dict.fromkeys(w.stream for w in base) if s in ns]
    order_n = [s for s in dict.fromkeys(w.stream for w in new) if s in bs]
    if order_b != order_n:
        diffs.append(Finding("(all)", f"outputs first written in another order\n      base: {order_b}\n"
                                      f"      new:  {order_n}"))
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
        diffs.append(Finding("(all)", f"writes interleave differently from write {i}: base wrote "
                                      f"{seq_b[i][0]}, new wrote {seq_n[i][0]}"))

    for stream in dict.fromkeys(list(bs) + list(ns)):
        b, n = bs.get(stream, []), ns.get(stream, [])
        if not n:
            diffs.append(Finding(stream, f"never written by new (base wrote it {len(b)} time(s))"))
            continue
        if not b:
            diffs.append(Finding(stream, f"only written by new ({len(n)} time(s))"))
            continue
        if len(b) != len(n):
            diffs.append(Finding(stream, f"written {len(b)} time(s) by base, {len(n)} by new"))
        for i, (wb, wn) in enumerate(zip(b, n)):
            if not opts.ignore_frames and wb.frame != wn.frame:
                diffs.append(Finding(stream, f"written on frame {wn.frame}, base on frame {wb.frame}", i))
            if wb.text == wn.text:
                continue
            vb, eb = jsondiff.parse(wb.text)
            vn, en = jsondiff.parse(wn.text)
            if eb or en:
                diffs.append(Finding(stream, f"text differs (base {eb or 'JSON'}, new {en or 'JSON'})", i))
                continue
            mb, mn = jsondiff.mask(vb), jsondiff.mask(vn)
            found = jsondiff.diff(mb.value, mn.value)
            for d in found:
                f = Finding(stream, d.describe(), i)
                (allowed if jsondiff.allowed(stream, d, opts.allow) else diffs).append(f)
            if not found and jsondiff.masked_text(wb.text, mb) != jsondiff.masked_text(wn.text, mn):
                f = Finding(stream, "same JSON, different text (whitespace or number formatting)", i)
                (diffs if opts.strict else notes).append(f)
    return diffs, allowed, notes


# ---- Running ----

def _labels(binaries: dict[str, Path], repeat: int) -> list[tuple[str, Path]]:
    out = []
    for label, binary in binaries.items():
        for r in range(repeat):
            out.append((label if r == 0 else f"{label}.{r + 1}", binary))
    return out


def run_game(game: games.Game, labels: list[tuple[str, Path]], out_dir: Path, opts: Options,
             play: bool = True) -> GameReport:
    rep = GameReport(game.name, game.about)
    game_dir = out_dir / game.name
    if play:
        with ThreadPoolExecutor(len(labels)) as pool:
            runs = list(pool.map(lambda lb: games.record(game, lb[1], game_dir, lb[0]), labels))
    else:
        runs = [games.Run(game.name, label, game_dir / label / "capture", game_dir / label / "user")
                for label, _ in labels]
    writes = {}
    for run in runs:
        rep.seconds[run.label] = run.seconds
        if run.error:
            rep.errors[run.label] = run.error
            continue
        w = run.writes()
        if not w:
            rep.errors[run.label] = "nothing was captured"
            continue
        writes[run.label] = w
        rep.writes[run.label] = len(w)
        rep.expectations[run.label] = games.check_expectations(game, w)
        rep.run_problems[run.label] = run_problems(w) + run.disk_problems
    base_label = labels[0][0]
    if base_label in writes:
        for label, w in writes.items():
            if label == base_label:
                continue
            d, a, n = compare_writes(writes[base_label], w, opts)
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
    for label, diffs in rep.differences.items():
        lines = grouped(diffs)
        for line in lines[:40]:
            print(f"    {label} vs {base_label}: {line}")
        if len(lines) > 40:
            print(f"    ... and {len(lines) - 40} more (see report.json)")
    for label, allowed in rep.allowed.items():
        if allowed:
            print(f"    {label}: {len(allowed)} allowed difference(s)")
    for label, notes in rep.notes.items():
        if notes:
            print(f"    {label}: {len(notes)} write(s) differ only in formatting (fails with --strict)")


def run(binaries: dict[str, Path], out_dir: Path, only: list[str] | None = None,
        opts: Options | None = None, repeat: int = 1, jobs: int | None = None,
        play: bool = True, games_dir: Path = games.GAMES_DIR) -> dict[str, GameReport]:
    opts = opts or Options()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    labels = _labels(binaries, repeat)
    todo = games.load_all(games_dir, only)
    if not todo:
        raise BullpenError(f"no games in {games_dir}")
    # Each emulator is single core: run several games at once, each on every build at the same time
    jobs = jobs or max(1, (os.cpu_count() or 2) // (2 * len(labels)))
    reports: dict[str, GameReport] = {}
    with ThreadPoolExecutor(jobs) as pool:
        for rep in pool.map(lambda g: run_game(g, labels, out_dir, opts, play), todo):
            print_report(rep, labels[0][0])
            reports[rep.name] = rep
    summary = {"builds": {label: str(b) for label, b in labels}, "allow": opts.allow,
               "strict": opts.strict, "ignore_frames": opts.ignore_frames,
               "games": {name: r.to_json() for name, r in reports.items()}}
    (out_dir / "report.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    bad = [r.name for r in reports.values() if not r.ok]
    print(f"\n{len(reports) - len(bad)} of {len(reports)} games match"
          + (f"; failing: {', '.join(bad)}" if bad else "") + f". Report: {out_dir / 'report.json'}")
    return reports


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--binary", action="append", required=True,
                    help="label=path to a dolphin-emu-nogui build; the first is the base")
    ap.add_argument("--out", type=Path, default=Path("bullpen-compare"))
    ap.add_argument("--games", type=Path, default=games.GAMES_DIR)
    ap.add_argument("--only", action="append")
    ap.add_argument("--allow", action="append", default=[])
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--ignore-frames", action="store_true")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--jobs", type=int, help="games played at once (default: half the cores / builds)")
    ap.add_argument("--recheck", action="store_true")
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
    opts = Options(allow=a.allow, strict=a.strict, ignore_frames=a.ignore_frames)
    reports = run(binaries, a.out, a.only, opts, a.repeat, a.jobs, play=not a.recheck, games_dir=a.games)
    return 0 if all(r.ok for r in reports.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
