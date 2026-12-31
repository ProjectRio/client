"""The play lab: play something in seconds, see what the stat file says about it, change it, and look
again. For finding the play that shows a bug; a play worth keeping then becomes a scenario.

    python -m bullpen.lab find pickoff steal               plays and kept games with these words in them
    python -m bullpen.lab show grounder_to_short           its situation and plan
    python -m bullpen.lab run grounder_to_short force_at_second
    python -m bullpen.lab run double --set "situation.half=top|bottom" --set "situation.outs=0|1|2"
    python -m bullpen.lab run single_to_center --binary old=<exe> --binary new=<exe>      what differs between builds
    python -m bullpen.lab run steal --trace runners g_Pitcher.anyCurveInput     values as they change
    python -m bullpen.lab run --plays my_plays.py          every play in its PLAYS, a dict of plays.Play
    python -m bullpen.lab branch grounder_to_short --at fielded \\
        --try '{"throw_to": "SECOND"}' --try '{"field": [[0, ["A"], [0, 128]], [5, []]], "run": [[0, ["Y"]]]}'

run plays each one's steps (not the rest of the game) and judges what's recorded so far by the answer
key. --set changes one part of every play (plays.Play.edit); "|" between values plays each, and more
than one --set plays every combination.

branch plays up to a moment inside a play, then tries different things from exactly there:
  --at contact, fielded (a fielder has it), thrown, caught, or pickoff, and "+N" for N frames later
       ("fielded+10"), or a value: "g_Runners[1].currentBase=2", "Outs=1+30"
  --try what the teams do from there on, frames counted from that moment:
       {"throw_to": "HOME", "hold": "runner 3 home"}   a GoodFielder goes on from there
       {"field": [[frame, buttons, stick], ...]}       the fielding team's controller, step by step
       {"run": [[frame, buttons, stick], ...]}         the batting team's (Y sends runners, X brings back)
       {}                                              nobody touches anything
       "|" can't be used here; give --try again, or --tries <file> with a JSON list
  --save <folder> writes each as a play from the start, whose steps say every input, after playing it
       from a fresh boot to see that it goes the same way.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

from . import answer_key, fielding, games, movie, msb, play, plays
from .client import Bullpen, BullpenError
from .fork import Fork, default_workers
from .msb import A, cond
from .trace import Tracing, field as trace_field

INDEX = Path(__file__).resolve().parents[1] / "plays-index.json"
BALL_STATE = fielding.G_BALL + 0x1BC9


# ---- What a play recorded ----

def event_line(e: dict) -> str:
    """An event of the stat file in one line."""
    contact = e.get("Pitch", {}).get("Contact", {})
    how = contact.get("Contact Result - Secondary") or contact.get("Contact Result - Primary") or ""
    first = contact.get("First Fielder", {})
    swing = e.get("Pitch", {}).get("Type of Swing", "None")
    how += f"{', ' if how else ''}{swing}" if swing != "None" else ""
    what = "pickoff" if "Pitch" not in e else " ".join(x for x in (e["Result of AB"], f"({how})" if how else "") if x)
    dead = e.get("Dead Ball Reason", "None")
    runners = [f"{who[7:]} {r['Runner Initial Base']}>{r['Runner Result Base']}"
               + (f" {r['Out Type']} out at {r['Out Location']}" if r["Out Type"] != "None" else "")
               + (f" steal {r['Steal']}" if r.get("Steal", "None") != "None" else "")
               for who in answer_key.RUNNERS if (r := e.get(who))]
    return " | ".join([
        f"{e['Event Num']}: {'bottom' if e['Half Inning'] else 'top'} {e['Inning']}, {e['Away Score']}-{e['Home Score']}, "
        f"{e['Outs']} out", what + (f", fielder {first['Fielder Position']}" if first else ""),
        f"outs +{e['Num Outs During Play']}, RBI {e['RBI']}" + (f", dead ball {dead}" if dead != "None" else ""),
        *runners])


def differences(a: Any, b: Any, path: str = "") -> list[str]:
    if isinstance(a, dict) and isinstance(b, dict):
        return [d for k in [*a, *(k for k in b if k not in a)] for d in
                differences(a.get(k), b.get(k), f"{path}/{k}" if path else str(k))]
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return [d for i, (x, y) in enumerate(zip(a, b)) for d in differences(x, y, f"{path}/{i}")]
    return [] if a == b else [f"{path}: {json.dumps(a)[:80]} > {json.dumps(b)[:80]}"]


@dataclass
class Result:
    name: str
    events: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    score: str = ""
    ended: bool = False
    trace: list[str] = field(default_factory=list)
    error: str | None = None
    seconds: float = 0.0
    play: plays.Play | None = None
    """What branch made, as a play from the start."""

    def text(self) -> str:
        out = [f"== {self.name}" + (f"  ERROR {self.error}" if self.error else "")]
        out += [f"   {line}" for line in self.trace]
        out += [f"   {event_line(e)}" for e in self.events]
        if self.score:
            out.append(f"   {self.score}{', game over' if self.ended else ''}")
        return "\n".join(out + [f"   ! {p}" for p in self.problems])


def _judge(pen: Bullpen, name: str) -> Result:
    """What the tracker has of the game so far."""
    msb.wait_for_pitch_ready(pen)
    ended = play.game_over(pen)
    if ended:
        play.finish_game(pen)
        pen.run(frames=60)
        stat = _decoded(pen)
        problems = answer_key.check(stat, answer_key.read_game_log(pen))
    else:
        stat = pen.stats()
        problems = answer_key.check(stat)
    state = msb.read_state(pen)
    return Result(name, stat["Events"], [str(p) for p in problems],
                  f"score {state.away_score}-{state.home_score}", ended)


def _decoded(pen: Bullpen) -> dict:
    files = sorted(pen.stat_files_dir.glob("decoded.*.json"))
    if not files:
        raise BullpenError("the game ended without a decoded stat file")
    return json.loads(files[-1].read_text(encoding="utf-8"))


# ---- Playing them ----

def _write_hud(folder: Path, a_play: plays.Play) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "hud.json"
    path.write_text(json.dumps(a_play.boot()), encoding="utf-8")
    return path


def _pen(a_play: plays.Play) -> dict:
    return {k: Path(v) if k == "codes" else v for k, v in a_play.pen.items()}


def _still(pen: Bullpen) -> None:
    """Where a Fork forks: at the game's start, with no wait of its own, so that a play goes as it
    would from a fresh boot (see play.find_step)."""


def _pitches_only(a_play: plays.Play) -> None:
    for step in a_play.plan:
        if step.get("do") in play.NOT_PITCHES:
            raise BullpenError(f"the lab doesn't play \"{step['do']}\" steps: use games.record")


def run(some: list[plays.Play], binary: Path | None = None, jobs: int | None = None,
        tracing: Tracing | None = None, report: Callable[[Result], None] | None = None) -> list[Result]:
    """Play each on one build. Plays that start from the same situation share an emulator."""
    jobs = jobs or default_workers()
    results: dict[int, Result] = {}
    groups: dict[str, list[int]] = {}
    for i, p in enumerate(some):
        try:
            _pitches_only(p)
            groups.setdefault(json.dumps([p.boot(), p.pen], sort_keys=True), []).append(i)
        except (BullpenError, ValueError, TypeError) as err:
            results[i] = Result(p.name, error=str(err).splitlines()[0])

    def group(key: str) -> None:
        members = groups[key]

        def one(pen: Bullpen, i: int) -> Result:
            started = time.time()
            try:
                play.play_plan(pen, some[i].plan)
                r = _judge(pen, some[i].name)
            except BullpenError as err:
                r = Result(some[i].name, error=str(err).splitlines()[0])
            r.trace = tracing.lines(pen) if tracing else []
            r.seconds = round(time.time() - started, 1)
            results[i] = r
            if report:
                report(r)
            return r

        with tempfile.TemporaryDirectory(prefix="bullpen-lab-", ignore_cleanup_errors=True) as tmp:
            workers = min(len(members), max(1, jobs // len(groups)))
            try:
                with Fork(_write_hud(Path(tmp), some[members[0]]), workers=workers, binary=binary,
                          log_dir=Path(tmp), until=_still, **_pen(some[members[0]])) as fork:
                    for i, r in zip(members, fork.map(one, members)):
                        if isinstance(r, BullpenError):
                            results[i] = Result(some[i].name, error=str(r).splitlines()[0])
            except BullpenError as err:
                for i in members:
                    results.setdefault(i, Result(some[i].name, error=str(err).splitlines()[0]))

    with ThreadPoolExecutor(jobs) as pool:
        list(pool.map(group, groups))
    return [results[i] for i in range(len(some))]


# ---- Going on from inside a play ----

def moment(text: str) -> tuple[str, int]:
    """("fielded", 10) from "fielded+10"."""
    m = re.fullmatch(r"(.+?)(?:\+(\d+))?", text)
    return m[1], int(m[2] or 0)


def _moment_field(name: str):
    """(the field to watch, the value it takes)."""
    named = {"fielded": (f"{BALL_STATE:#x}:u8", 1), "thrown": (f"{BALL_STATE:#x}:u8", 2), "caught": ("ContactResult", 3)}
    if name in named:
        return trace_field(named[name][0]), named[name][1]
    if m := re.fullmatch(r"(.+)=(-?[\d.]+)", name):
        return trace_field(m[1]), float(m[2])
    raise BullpenError(f"{name} isn't a moment: use contact, fielded, thrown, caught, pickoff or <field>=<value>")


def find_moment(pen: Bullpen, a_play: plays.Play, at: str, step: int) -> tuple[int, int]:
    """Plays to the end of one step. (the frame its inputs count from, the frame of the moment)."""
    name, later = moment(at)
    is_pickoff = "pickoff" in a_play.plan[step]
    start = trace_field("LiveBallReason" if is_pickoff else "ContactMade")
    watched = [start] + ([_moment_field(name)[0]] if name not in ("contact", "pickoff") else [])
    play.play_plan(pen, a_play.plan[:step])
    with Tracing([f"{f.addr:#x}:{f.type}={i}" for i, f in enumerate(watched)]) as tracing:
        play.play_step(pen, a_play.plan[step])
        rows = tracing.values(pen)
    began = next((n for n in range(1, len(rows)) if rows[n][1]["0"] and not rows[n - 1][1]["0"]), None)
    if began is None:
        raise BullpenError(f"step {step} of {a_play.name} has no {'pickoff' if is_pickoff else 'contact'} to go on from")
    n = began
    if len(watched) > 1:
        want = _moment_field(name)[1]
        n = next((n for n in range(began, len(rows)) if rows[n][1]["1"] == want), None)
        if n is None:
            raise BullpenError(f"{name} never comes in step {step} of {a_play.name}; "
                               f"it was {sorted({r[1]['1'] for r in rows[began:]})[:12]}")
    if n + later >= len(rows):
        raise BullpenError(f"{at} is after the play is over")
    return rows[began][0], rows[n][0] + later


def _inputs(pads: list, port: int) -> list[list]:
    """A controller's part of a movie as play.py's [[frame, buttons, stick], ...]."""
    out, last = [], None
    for n, held in enumerate(pads):
        if held[port] != last:
            pad = movie.unpack(held[port])
            stick = [] if pad["stick"] == [128, 128] else [pad["stick"]]
            if n or pad["buttons"] or stick:
                out.append([n, pad["buttons"], *stick])
            last = held[port]
    return out


def _go_on(pen: Bullpen, bat: int, what: dict, is_pickoff: bool) -> None:
    """The rest of the play, from the moment it was branched at."""
    unknown = set(what) - {"field", "run", "throw_to", "hold", "wild", "name"}
    if unknown:
        raise BullpenError(f"a try has field, run, throw_to, hold, wild or name, not {', '.join(sorted(unknown))}")
    over = ([cond(A.LiveBallReason, 0), cond(A.GameControlStateCurr, msb.END_OF_GAME), cond(A.GameControlStateCurr, msb.MVP)]
            if is_pickoff else [cond(A.PitchThrown, 0), cond(A.GameControlStateCurr, msb.LIVE_BALL, "!=")])
    if any(k in what for k in ("throw_to", "hold", "wild")):
        if "field" in what or is_pickoff:
            raise BullpenError("throw_to is for a hit, and instead of field")
        args: dict = {"throw_to": what.get("throw_to", "FIRST")}
        if what.get("wild"):
            args["wild"] = what["wild"]
        if what.get("hold"):
            _, runner, base = what["hold"].split()
            args["hold_until"] = fielding.runner_touched(int(runner), ("first", "second", "third", "home").index(base) + 1)
        fielding.script(pen, bat, what.get("run", []))
        fielder = fielding.GoodFielder(1 - bat, **args)
        now = fielding.Frame(frame=fielding.read_ball(pen).frames_since_hit, ball=fielding.read_ball(pen),
                             fielders=fielding.read_fielders(pen))
        fielder.step(pen, now)
        fielding.trace_play(pen, driver=fielder)
    else:
        fielding.script(pen, 1 - bat, what.get("field", []))
        fielding.script(pen, bat, what.get("run", []))
        last = max([s[0] for s in what.get("field", []) + what.get("run", [])], default=0)
        pen.run(until=over, frames=max(last + 60, 900))
    pen.pad_clear()
    if not pen.run(until=over, frames=1).get("matched") and (is_pickoff or pen.read(A.PitchThrown)):
        play._send_runners(pen, bat, over)


def branch(a_play: plays.Play, at: str, tries: list[dict], step: int = 0, binary: Path | None = None,
           jobs: int | None = None, tracing: Tracing | None = None, confirm: bool = False,
           report: Callable[[Result], None] | None = None) -> list[Result]:
    """Each try from the same moment inside a step of the play. With confirm, each is played again
    from a fresh boot as a plan of its own."""
    _pitches_only(a_play)
    if not 0 <= step < len(a_play.plan):
        raise BullpenError(f"{a_play.name} has steps 0 to {len(a_play.plan) - 1}")
    the_step = a_play.plan[step]
    if the_step.get("do") != "at_bat":
        raise BullpenError(f"step {step} of {a_play.name} is \"{the_step.get('do')}\", against the CPU: "
                           "only an at_bat, with both teams on controllers, can be gone on from")
    is_pickoff = "pickoff" in the_step
    with tempfile.TemporaryDirectory(prefix="bullpen-lab-", ignore_cleanup_errors=True) as tmp:
        with Bullpen(hud=str(_write_hud(Path(tmp), a_play)), paused=True, log_dir=Path(tmp) / "first",
                     **{**({"binary": Path(binary)} if binary else {}), **_pen(a_play)}) as pen:
            began, frame = find_moment(pen, a_play, at, step)
            whole = movie.Movie.of(pen)
        workers = min(len(tries), jobs or default_workers())

        def one(pen: Bullpen, what: dict) -> Result:
            started = time.time()
            side = pen.read(A.BattingTeam, 4)
            _go_on(pen, side, what, is_pickoff)
            pads = movie.Movie.of(pen).pads[began + 1:]     # a script's frame 0 is the one after it is given
            made = {k: v for k, v in the_step.items() if k not in ("field", "run")}
            made["field"] = {"inputs": _inputs(pads, 1 - side)}
            if batting := _inputs(pads, side):
                made["run"] = batting
            name = what.get("name") or f"{a_play.name} @{at} {json.dumps({k: v for k, v in what.items() if k != 'name'})}"
            r = _judge(pen, name)
            r.trace = tracing.lines(pen) if tracing else []
            r.play = replace(a_play, name=name, about=f"{a_play.about}; from {at}: {json.dumps(what)}",
                             plan=[*a_play.plan[:step], made])
            r.seconds = round(time.time() - started, 1)
            if report and not confirm:
                report(r)
            return r

        with Fork(movie=whole.until(frame), workers=workers, binary=binary, log_dir=Path(tmp)) as fork:
            done = fork.map(one, tries)
    results = [Result(json.dumps(t), error=str(r).splitlines()[0]) if isinstance(r, BullpenError) else r
               for t, r in zip(tries, done)]
    if confirm:
        good = [r for r in results if r.play]
        for r, again in zip(good, run([r.play for r in good], binary, jobs)):
            if again.error or differences(r.events, again.events):
                r.error = "from a fresh boot it goes another way: " + (again.error or "; ".join(
                    differences(r.events, again.events)[:3]))
        for r in results:
            if report:
                report(r)
    return results


# ---- Finding one ----

def index_runs(folder: Path) -> dict[str, list[str]]:
    """{kept game: its events in a line each}, from the runs under a folder (compare's or test's)."""
    from . import capture, situations
    out: dict[str, list[str]] = {}
    names = {f.name for f in games.GAMES_DIR.iterdir()}
    for run_dir in sorted({p.parent for p in Path(folder).rglob("capture") if p.is_dir()}):
        name = next((part for part in reversed(run_dir.parts) if part in names), None)
        about = run_dir.parent / "run.json"
        if name is None and about.exists():
            name = next((v for v in _strings(json.loads(about.read_text(encoding="utf-8"))) if v in names), None)
        if name is None or name in out:
            continue
        stat = games.decoded_stat_file(capture.load(run_dir / "capture"))
        if stat is None:
            continue
        said, tagged = situations.summary(stat), situations.tags(stat)
        # The taken pitches that play out the rest of a game say nothing
        out[name] = [f"{said[n]} [{', '.join(tagged[n])}]" for n in said if n < 6 or tagged[n]][:12]
    return out


def _strings(obj: Any) -> list[str]:
    if isinstance(obj, dict):
        return [s for v in obj.values() for s in _strings(v)]
    if isinstance(obj, list):
        return [s for v in obj for s in _strings(v)]
    return [obj] if isinstance(obj, str) else []


def find(words: list[str]) -> list[str]:
    """A line for each play and kept game that has every word in its name, what it's for or what happens
    in it. A word matches the start of a word, so "steal" finds "stealing"."""
    index = json.loads(INDEX.read_text(encoding="utf-8")) if INDEX.exists() else {}
    rows = [(p.name, "library", p.about, json.dumps([p.situation, p.plan]), []) for p in plays.LIBRARY.values()]
    rows += [(g.name, "kept", g.about, json.dumps([g.made_by, g.expect, g.categories]), index.get(g.name, []))
             for g in games.load_all()]
    wanted = [re.compile(r"(?<![a-z0-9])" + re.escape(w.lower())) for w in words]
    out = []
    for name, kind, about, detail, events in rows:
        everything = " ".join((name.replace("_", " "), about, detail, *events)).lower()
        if all(w.search(everything) for w in wanted):
            hits = [e for e in events if words and any(w.search(e.lower()) for w in wanted)]
            out.append(f"{name}  ({kind}) {about}" + "".join(f"\n      {e}" for e in hits[:3]))
    return out


def _load_plays(path: Path) -> list[plays.Play]:
    spec = importlib.util.spec_from_file_location("lab_plays", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if isinstance(module.PLAYS, dict):
        return [replace(p, name=name) for name, p in module.PLAYS.items()]
    return list(module.PLAYS)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("find")
    f.add_argument("words", nargs="*")
    s = sub.add_parser("show")
    s.add_argument("name")
    i = sub.add_parser("index", help="keep what happens in each kept game, from a folder of runs, for find")
    i.add_argument("runs", type=Path)
    for name in ("run", "branch"):
        p = sub.add_parser(name)
        p.add_argument("names", nargs="*" if name == "run" else 1)
        p.add_argument("--set", action="append", default=[], metavar="PART=VALUE", dest="changes")
        p.add_argument("--binary", action="append", default=[], metavar="[LABEL=]EXE")
        p.add_argument("--trace", nargs="+", default=[], metavar="FIELD", help="see python -m bullpen.trace --help")
        p.add_argument("--jobs", type=int, default=min(4, default_workers()), help="emulators at once (4)")
        p.add_argument("--only", metavar="REGEX", help="print only the results that say this")
        if name == "run":
            p.add_argument("--plays", type=Path, metavar="FILE.py")
        else:
            p.add_argument("--at", required=True)
            p.add_argument("--step", type=int, default=0, help="which of the plan's steps (the first)")
            p.add_argument("--try", action="append", default=[], dest="tries", metavar="JSON")
            p.add_argument("--tries", type=Path, dest="tries_file", metavar="FILE.json")
            p.add_argument("--save", type=Path, metavar="FOLDER")
    a = ap.parse_args(argv)
    started = time.time()
    try:
        if a.cmd == "find":
            found = find(a.words)
            print("\n".join(found) or "nothing")
            return 0 if found else 1
        if a.cmd == "show":
            print(json.dumps(plays.get(a.name).to_dict(), indent=1))
            return 0
        if a.cmd == "index":
            found = index_runs(a.runs)
            INDEX.write_text(json.dumps(found, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
            print(f"{len(found)} games in {INDEX.name}")
            return 0
        some = [plays.get(n) for n in a.names]
        if a.cmd == "run" and a.plays:
            some += _load_plays(a.plays)
        if not some:
            raise BullpenError("name a play, or give --plays")
        some = [v for p in some for v in p.vary(a.changes)]
        builds = {(b.partition("=")[0] if "=" in b else f"build {n + 1}"): Path(b.rpartition("=")[2])
                  for n, b in enumerate(a.binary)} or {"": None}
        if a.cmd == "branch":
            tries = [json.loads(t) for t in a.tries]
            if a.tries_file:
                tries += json.loads(a.tries_file.read_text(encoding="utf-8"))
            tries = tries or [{}]
    except (BullpenError, OSError, ValueError) as err:
        print(err)
        return 2
    done: dict[str, list[Result]] = {}
    tracing = Tracing(a.trace) if a.trace else None

    def everything() -> None:
        for label, exe in builds.items():
            if a.cmd == "run":
                done[label] = run(some, exe, a.jobs, tracing)
            else:
                done[label] = [r for p in some for r in branch(p, a.at, tries, a.step, exe, a.jobs, tracing,
                                                               confirm=bool(a.save))]
    try:
        if tracing:
            with tracing:
                everything()
        else:
            everything()
    except BullpenError as err:
        print(err)
        return 2
    labels = list(done)
    wrong = 0
    for n, first in enumerate(done[labels[0]]):
        out = []
        for label in labels:
            r = done[label][n]
            wrong += bool(r.problems or r.error)
            differs = differences(first.events, r.events) if label != labels[0] else []
            if label == labels[0] or r.error or differs or r.problems != first.problems:
                out.append(r.text().replace("== ", f"== [{label}] " if label else "== ", 1))
                out += [f"   ~ {d}" for d in differs[:12]] + ([f"   ~ and {len(differs) - 12} more"] if len(differs) > 12 else [])
            else:
                out.append(f"   [{label}] the same")
        text = "\n".join(out)
        if not a.only or re.search(a.only, text):
            print(text)
        if a.cmd == "branch" and a.save and first.play and not first.error:
            a.save.mkdir(parents=True, exist_ok=True)
            path = a.save / f"{plays_slug(first.name)}-{n}.json"
            path.write_text(json.dumps(first.play.to_dict(), indent=1) + "\n", encoding="utf-8")
            print(f"   saved {path}")
    total = sum(len(r) for r in done.values())
    print(f"{total} played in {time.time() - started:.0f} s, {wrong} with a problem or error")
    return 1 if wrong else 0


def plays_slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:50]


if __name__ == "__main__":
    sys.exit(main())
