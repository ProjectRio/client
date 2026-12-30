"""Check the tools that play the game by program, each against the game itself.

    python -m bullpen.control_check [--binary <build>] [--only movie]

  look      a Look says what reading the emulator bit by bit does, and looking at every frame of a run in one go
            gives the same as stepping
  movie     a play driven by plans, with a forced bobble, plays back the same from a snapshot and from a fresh boot,
            and an edited one is caught
  luck      the random numbers step as foreseen, a draw gives what it's told to, and the same seed the same hit
  search    it throws a batter out, the same way whether two emulators look or three, and its movie replays from a boot
  episodes  the same seed gives the same episode, and others others
"""

from __future__ import annotations

import argparse
import random
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Iterator

from . import batting, env, fielding, msb, observe, play, rng, search
from .client import Bullpen, BullpenError, _default_binary
from .fork import Fork
from .hud import boot_hud
from .movie import Desync, Movie, digest
from .players import Solid


def _hud(folder: Path, **situation: Any) -> str:
    return str(boot_hud(folder, **{**dict(innings_selected=3, inning=3, half="top", outs=0, runners="1", lead=3,
                                          home_player="Bullpen 2"), **situation}))


def _grounder(pen: Bullpen) -> None:
    msb.wait_for_pitch_ready(pen)
    batting.pitch(pen, 1, "change-up")
    batting.swing(pen, port=0, aim=100, hit=(0x480, -20, 110))


def _started(folder: Path, binary: Path, **situation: Any) -> Bullpen:
    pen = Bullpen(hud=_hud(folder, **situation), binary=binary).start()
    try:
        msb.wait_for_game_start(pen)
        msb.wait_for_pitch_ready(pen)
    except BaseException:
        pen.close()
        raise
    return pen


def look(folder: Path, binary: Path) -> Iterator[str]:
    with _started(folder, binary, runners="1,3") as pen:
        for when in ("before the pitch", "live"):
            now = observe.look(pen)
            for name, seen, read in (("state", now.state, msb.read_state), ("ball", now.ball, fielding.read_ball),
                                     ("fielders", now.fielders, fielding.read_fielders),
                                     ("batter", now.batter, batting.read_batter), ("pitch", now.pitch, batting.read_pitch)):
                if seen != read(pen):
                    yield f"{when}: the {name} isn't what the emulator reads"
            if len(now.features()) != len(observe.FEATURES):
                yield f"{when}: {len(now.features())} features have {len(observe.FEATURES)} names"
            if when == "live":
                break
            batting.pitch(pen, 1, "change-up")
            batting.swing(pen, port=0, aim=100, hit=(0x500, 300, 130))
        pen.snapshot("live")
        stepped = [observe.step(pen).data for _ in range(120)]
        pen.restore("live")
        sampled = observe.watch(pen, 120)
        if [s.data for s in sampled] != stepped:
            yield "looking at each frame of one run isn't the same as stepping through it"
        if [s.frame for s in sampled] != list(range(sampled[0].frame, sampled[0].frame + 120)) or (
                sampled[-1].frame != pen.status()["frame"]):
            yield "the looks aren't at the frames they say"


def movie(folder: Path, binary: Path) -> Iterator[str]:
    with _started(folder, binary) as pen:
        start = pen.status()["frame"]
        pen.snapshot("start")
        play.play_step(pen, {"do": "at_bat", "pitch": "curve", "swing": {"kind": "charge", "aim": 100}})
        pen.restore("start")    # the log has to forget that one
        play.play_plan(pen, [
            {"do": "at_bat", "pitch": "change-up", "swing": {"aim": 100, "hit": [0x500, 300, 130]}, "bobble": True},
            {"do": "at_bat", "pitch": "slider", "swing": {"aim": 60}}])
        whole, part, stats = Movie.of(pen), Movie.of(pen, since=start), pen.stats()
        if Movie.loads(whole.dumps()) != whole:
            yield "a movie isn't the same once saved and loaded"
        pen.restore("start")
        part.play(pen)      # raises if it isn't the same game
    with whole.emulator(binary=binary) as pen:
        whole.play(pen, check_every=100)
        again = pen.stats()
        if again["Events"] != stats["Events"]:
            yield "the stat file's events are different when the movie plays from a boot"
    edited = whole.hold(start, 1, None, len(whole) - start)     # the pitcher never pitches
    edited.checks = dict(whole.checks)
    with edited.emulator(binary=binary) as pen:
        try:
            edited.play(pen)
            yield "an edited movie passes for the one it was"
        except Desync as err:
            if err.after < start - 100 or err.frame > start + 500:
                yield f"with no pitch from frame {start} on, it was noticed between {err.after} and {err.frame}"


def luck(folder: Path, binary: Path) -> Iterator[str]:
    with _started(folder, binary) as pen:
        now = observe.look(pen).random
        for n, after in enumerate(observe.watch(pen, 60)):
            now = rng.advance(*now)
            if after.random != now:
                yield f"{n + 1} frames on, the numbers are {after.random}, not {now}"
                break
        pen.snapshot("ready")

        def hit(seed: int) -> tuple:
            pen.restore("ready")
            batting.pitch(pen, 1, "change-up")
            rng.seed(pen, seed)
            s = batting.swing(pen, port=0, aim=100)
            return s.horizontal_angle, s.vertical_angle, s.horizontal_power
        hits = [hit(n) for n in range(4)]
        if [hit(n) for n in range(4)] != hits:
            yield "the same luck doesn't give the same hit"
        if len(set(hits)) < 3:
            yield f"other luck gives the same hits: {hits}"
        pen.restore("ready")
        with rng.held(pen, 5, 9):
            pen.run(frames=3)
            if rng.read(pen) != (5, 9):
                yield f"held at 5 and 9, the numbers are {rng.read(pen)}"
        # calculateBobble draws below 1000, and a fielder drops the ball if that's under their chance
        for value, bobbles in ((0, True), (999, False)):
            pen.restore("ready")
            batting.pitch(pen, 1, "change-up")
            batting.swing(pen, port=0, aim=100, hit=(0x500, 300, 130))
            with rng.forced(pen, {"calculateBobble": value}):
                trace = fielding.trace_play(pen, driver=fielding.GoodFielder(1), max_frames=200)
            dropped = any(f.bobble > 1 for frame in trace.frames for f in frame.fielders)
            if dropped != bobbles:
                yield f"with calculateBobble drawing {value}, the ball was {'' if dropped else 'not '}dropped"


def search_(folder: Path, binary: Path) -> Iterator[str]:
    goal = search.reach(lambda now: now.state.outs_during_play > 0)
    hud = _hud(folder, runners="none")

    def one(workers: int) -> search.Found:
        with Fork(hud, workers=workers, binary=binary, until=_grounder) as fork:
            return search.search(fork, goal, ports=[1], frames=240, tries=32, batch=16, every=4, seconds=600,
                                 seed=1, tidy=workers == 3)
    with ThreadPoolExecutor(2) as pool:
        few, more = pool.map(one, (2, 3))
    found = [few, more]
    if not all(f.reached for f in found):
        yield f"32 tries never threw a batter out: {[f.score for f in found]}"
        return
    if few.history != more.history:
        yield f"two emulators and three found different things: {few.history} and {more.history}"
    if more.score < few.score:
        yield f"tidied up, the find got worse: {few.score} became {more.score}"
    with more.movie.emulator(binary=binary) as pen:
        more.movie.play(pen)
        if not observe.look(pen).state.outs_during_play:
            yield "played from a boot, the find doesn't get the out"


def episodes(folder: Path, binary: Path) -> Iterator[str]:
    with env.Env(_hud(folder), port=0, opponent=Solid(1), until="pitch", binary=binary) as e:
        def episode(seed: int) -> tuple:
            pick = random.Random(seed)
            e.reset(seed=seed)
            total = 0.0
            for _ in range(3000):
                _, reward, ended, cut_short, _ = e.step(pick.randrange(len(e.actions)))
                total += reward
                if ended or cut_short:
                    return total, digest(e.pen), e.now.frame
            raise BullpenError("an episode of one pitch never ended")
        once = [episode(n) for n in range(3)]
        if [episode(n) for n in range(3)] != once:
            yield "the same seed doesn't give the same episode"
        if len(set(once)) < 3:
            yield "other seeds give the same episode"


CHECKS: dict[str, Callable[[Path, Path], Iterator[str]]] = {
    "look": look, "movie": movie, "luck": luck, "search": search_, "episodes": episodes}


def check(name: str, binary: Path) -> list[str]:
    with tempfile.TemporaryDirectory(prefix="bullpen-control-") as folder:
        try:
            return list(CHECKS[name](Path(folder), Path(binary)))
        except (BullpenError, AssertionError) as err:
            return [str(err)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--binary", type=Path)
    ap.add_argument("--only", action="append", choices=sorted(CHECKS))
    a = ap.parse_args(argv)
    names = a.only or list(CHECKS)

    def one(name: str) -> tuple[list[str], float]:
        started = time.time()
        return check(name, a.binary or _default_binary()), time.time() - started
    failed = 0
    with ThreadPoolExecutor(3) as pool:
        for name, (problems, seconds) in zip(names, pool.map(one, names)):
            failed += bool(problems)
            print(f"{'FAIL' if problems else 'PASS'}  {name}  ({seconds:.0f} s)")
            print("".join(f"      {p}\n" for p in problems), end="")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
