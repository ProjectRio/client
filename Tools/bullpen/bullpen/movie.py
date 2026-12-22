"""Movies: every input to a game, frame by frame, to keep, edit and play back.

The emulator keeps the log itself, whatever drove the game (a plan, a player, a search, by hand), and
the log follows snapshots, so after any of that

    movie = Movie.of(pen)      # everything that led to the game as it is now
    movie.save("play.movie")
    python -m bullpen.movie play.movie                       # plays it from a fresh boot and checks it

A movie is a text file. Each line is a number of frames, and what the controllers hold through them:

    1865                                nobody holds anything
    3     1: A                          player 1's A
    1     1: B 255,128   2: A+R         player 1's B with the stick right; player 2's A and R
    @write 80892990 4 1                 a write to memory (@code: to the game's code), or @reset
    @check 9d3fa210                     the game's memory should look like this here

Sticks run from 0 to 255 with 128 centred, x then y; c=x,y is the C stick, and l= and r= how far the
triggers are pulled. Lines starting with # are notes.
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .client import Bullpen, BullpenError
from .observe import BLOCKS

BUTTONS = {"A": 0x100, "B": 0x200, "X": 0x400, "Y": 0x800, "START": 0x1000, "Z": 0x10, "L": 0x40, "R": 0x20,
           "LEFT": 1, "RIGHT": 2, "DOWN": 4, "UP": 8}
NEUTRAL = 0x0000_8080_8080_0000
Pads = tuple[int, int, int, int]
NOBODY: Pads = (NEUTRAL,) * 4

# What about a Bullpen changes how the same inputs play out
_BOOT = ("no_replays", "draw", "input_delay", "extra_args")


class Desync(BullpenError):
    """A movie played back differently from the game it was made from."""

    def __init__(self, frame: int, after: int):
        super().__init__(f"the game went another way between frames {after} and {frame}")
        self.frame, self.after = frame, after


def pack(pad: dict | None) -> int:
    """A pad as Bullpen.pad and step take it, as the 8 bytes a movie holds."""
    pad = pad or {}
    buttons = 0
    for name in pad.get("buttons") or []:
        if name.upper() not in BUTTONS:
            raise BullpenError(f"no button is called {name}: they are {', '.join(BUTTONS)}")
        buttons |= BUTTONS[name.upper()]
    x, y = pad.get("stick") or (128, 128)
    cx, cy = pad.get("cstick") or (128, 128)
    left = pad.get("l", 255 if buttons & BUTTONS["L"] else 0)
    right = pad.get("r", 255 if buttons & BUTTONS["R"] else 0)
    return int.from_bytes(buttons.to_bytes(2, "big") + bytes((x, y, cx, cy, left, right)), "big")


def unpack(v: int) -> dict:
    """And back."""
    b = v.to_bytes(8, "big")
    held = int.from_bytes(b[:2], "big")
    return {"buttons": [n for n, bit in BUTTONS.items() if held & bit], "stick": [b[2], b[3]],
            "cstick": [b[4], b[5]], "l": b[6], "r": b[7]}


def _pad_text(v: int) -> str:
    p = unpack(v)
    out = ["+".join(p["buttons"])] if p["buttons"] else []
    if p["stick"] != [128, 128]:
        out.append("{},{}".format(*p["stick"]))
    if p["cstick"] != [128, 128]:
        out.append("c={},{}".format(*p["cstick"]))
    for side in "lr":
        if p[side] != (255 if side.upper() in p["buttons"] else 0):
            out.append(f"{side}={p[side]}")
    return " ".join(out)


def _parse_pad(text: str) -> int:
    pad: dict[str, Any] = {}
    for word in text.split():
        if m := re.fullmatch(r"(c=)?(\d+),(\d+)", word):
            pad["cstick" if m[1] else "stick"] = (int(m[2]), int(m[3]))
        elif m := re.fullmatch(r"([lr])=(\d+)", word):
            pad[m[1]] = int(m[2])
        else:
            pad["buttons"] = word.split("+")
    try:
        return pack(pad)
    except ValueError:
        raise BullpenError(f"sticks and triggers run from 0 to 255: {text}") from None


def digest(pen: Bullpen) -> str:
    """The match's own memory, in brief: two games at the same digest stand the same."""
    crc = 0
    for addr, length in BLOCKS:
        crc = zlib.crc32(pen.read_bytes(addr, length), crc)
    return f"{crc:08x}"


@dataclass
class Movie:
    pads: list[Pads] = field(default_factory=list)
    """What the four controllers hold, one entry a frame."""
    events: list[dict] = field(default_factory=list)
    """Writes to memory and resets, each with the frame it comes before."""
    checks: dict[int, str] = field(default_factory=dict)
    """The game's digest after so many frames."""
    start: int = 0
    """The emulator's frame the movie begins at: 0 is the boot."""
    boot: dict = field(default_factory=dict)
    hud: dict | None = None
    """The HUD file it was booted with."""
    codes: str | None = None

    def __len__(self) -> int:
        return len(self.pads)

    @classmethod
    def of(cls, pen: Bullpen, since: int | None = None) -> "Movie":
        """What led to the game as it is now, from the boot; or since a frame, such as a snapshot's."""
        log = pen.movie()
        pads: list[Pads] = []
        for frames, held in log["pads"]:
            pads += [tuple(int(held[i:i + 16], 16) for i in range(0, 64, 16))] * frames
        movie = cls(pads=pads, start=log["start"], events=[
            {**e, "frame": e["frame"] - log["start"]} for e in log["events"]],
            boot={k: getattr(pen, k) for k in _BOOT if getattr(pen, k)},
            hud=json.loads(Path(pen.hud).read_text(encoding="utf-8")) if pen.hud else None,
            codes=Path(pen.codes).read_text(encoding="utf-8") if pen.codes else None)
        movie.checks[len(movie)] = digest(pen)
        return movie.after(since - movie.start) if since is not None else movie

    # ---- Editing. Frames count from the movie's start, and each of these gives a new movie: what was
    # checked before stops being true past the first frame that changes.

    def _with(self, pads: list[Pads], events: list[dict], same_until: int) -> "Movie":
        return Movie(pads, sorted(events, key=lambda e: e["frame"]),
                     {f: d for f, d in self.checks.items() if f <= same_until},
                     self.start, dict(self.boot), self.hud, self.codes)

    def until(self, frame: int) -> "Movie":
        """The first `frame` frames."""
        return self._with(self.pads[:frame], [e for e in self.events if e["frame"] < frame], frame)

    def after(self, frame: int) -> "Movie":
        """The rest, to play from a snapshot taken there."""
        if not 0 <= frame <= len(self):
            raise BullpenError(f"the movie has {len(self)} frames, not {frame}")
        m = self._with(self.pads[frame:], [{**e, "frame": e["frame"] - frame} for e in self.events
                                           if e["frame"] >= frame], -1)
        m.checks = {f - frame: d for f, d in self.checks.items() if f > frame}
        m.start = self.start + frame
        return m

    def then(self, other: "Movie") -> "Movie":
        """This one, then the other."""
        n = len(self)
        m = self._with(self.pads + other.pads,
                       self.events + [{**e, "frame": e["frame"] + n} for e in other.events], n)
        if other.start == self.start + n:
            m.checks.update({f + n: d for f, d in other.checks.items()})
        return m

    def hold(self, frame: int, port: int, pad: dict | None, frames: int = 1) -> "Movie":
        """One controller holding this from `frame`, for so many frames; None is nothing."""
        pads = self.pads + [NOBODY] * (frame + frames - len(self))
        value = pack(pad)
        for f in range(frame, frame + frames):
            pads[f] = (*pads[f][:port], value, *pads[f][port + 1:])
        return self._with(pads, list(self.events), frame)

    def insert(self, frame: int, frames: int) -> "Movie":
        """So many frames more before `frame`, with nothing held."""
        return self._with(self.pads[:frame] + [NOBODY] * frames + self.pads[frame:],
                          [{**e, "frame": e["frame"] + (frames if e["frame"] >= frame else 0)}
                           for e in self.events], frame)

    def delete(self, frame: int, frames: int) -> "Movie":
        """Without the frames from `frame`. Writes made during them come at the join."""
        def moved(f: int) -> int:
            return f if f < frame else max(frame, f - frames)
        return self._with(self.pads[:frame] + self.pads[frame + frames:],
                          [{**e, "frame": moved(e["frame"])} for e in self.events], frame)

    # ---- Playing

    def emulator(self, **pen_args: Any) -> Bullpen:
        """A Bullpen set up as the movie's was, to start (or use with `with`) and play() it in. It keeps
        what it needs in its own throwaway folder."""
        if self.start:
            raise BullpenError(f"this movie begins at frame {self.start}, so it plays from a snapshot there")
        folder = Path(tempfile.mkdtemp(prefix="bullpen-movie-"))
        import atexit
        import shutil
        atexit.register(shutil.rmtree, folder, ignore_errors=True)
        hud = codes = None
        if self.hud is not None:
            hud = folder / "hud.json"
            hud.write_text(json.dumps(self.hud), encoding="utf-8")
        if self.codes is not None:
            codes = folder / "codes.txt"
            codes.write_text(self.codes, encoding="utf-8")
        return Bullpen(**{**self.boot, "hud": str(hud) if hud else None, "codes": codes, "paused": True,
                          **pen_args})

    def play(self, pen: Bullpen, *, check: bool = True, check_every: int = 0) -> None:
        """Play it from where the emulator is, which must be where the movie begins: the boot, or the
        snapshot its start was. Raises Desync if the game goes another way than it did (check=False
        plays on regardless). check_every adds a check each that many frames, to keep in the movie."""
        at = pen.status()["frame"]
        # A paused start has run the first frame, which no controller has a say in
        done = 1 if self.start == 0 and at == 1 and self.pads[:1] in ([], [NOBODY]) else 0
        if at != self.start + done:
            raise BullpenError(f"the movie begins at frame {self.start}, and the game is at {at}: start the "
                               "emulator with paused=True for a movie from the boot")
        pen.play_pads([[n, "".join(f"{v:016x}" for v in p)] for n, p in _runs(self.pads[done:])])
        stops: dict[int, list[dict]] = {}
        for e in self.events:
            stops.setdefault(e["frame"], []).append(e)
        checks = self.checks if check else {}
        extra = range(check_every, len(self), check_every) if check_every else ()
        good = 0
        for stop in sorted({len(self), *stops, *checks, *extra}):
            if stop > len(self):
                break
            if stop > done:
                pen.run(frames=stop - done)
                done = stop
            if stop in checks or stop in extra:
                now = digest(pen)
                if checks.get(stop, now) != now:
                    raise Desync(stop, good)
                self.checks[stop], good = now, stop
            for e in stops.get(stop, ()):
                if e.get("reset"):
                    pen.reset()
                elif e["code"]:
                    pen.write_code(e["addr"], e["value"])
                else:
                    pen.write(e["addr"], e["value"], e["size"])

    # ---- As text

    def dumps(self) -> str:
        out = ["bullpen movie 1", f"start {self.start}"]
        if self.boot:
            out.append("boot " + json.dumps(self.boot))
        if self.codes is not None:
            out.append("codes " + json.dumps(self.codes))
        if self.hud is not None:
            out.append("hud " + json.dumps(self.hud))
        marks: dict[int, list[str]] = {f: [f"@check {d}"] for f, d in self.checks.items()}
        for e in self.events:
            marks.setdefault(e["frame"], []).append(
                "@reset" if e.get("reset") else f"@code {e['addr']:08x} {e['value']:08x}" if e["code"] else
                f"@write {e['addr']:08x} {e['size']} {e['value']:x}")
        done = 0
        for stop in sorted({0, len(self), *marks}):
            for n, held in _runs(self.pads[done:stop]):
                pads = [f"{port + 1}: {_pad_text(v)}" for port, v in enumerate(held) if v != NEUTRAL]
                out.append("   ".join([f"{n:<5}", *pads]).rstrip())
            done = max(done, stop)
            out += marks.get(stop, [])
        return "\n".join(out) + "\n"

    @classmethod
    def loads(cls, text: str) -> "Movie":
        lines = text.splitlines()
        if not lines or lines[0].strip() != "bullpen movie 1":
            raise BullpenError("not a Bullpen movie: the first line should be 'bullpen movie 1'")
        m = cls()
        for number, line in enumerate(lines[1:], start=2):
            line = line.strip()
            word, _, rest = line.partition(" ")
            try:
                if not line or line.startswith("#"):
                    continue
                if word == "start":
                    m.start = int(rest)
                elif word in ("boot", "hud", "codes"):
                    setattr(m, word, json.loads(rest))
                elif word == "@check":
                    m.checks[len(m)] = rest.strip()
                elif word == "@reset":
                    m.events.append({"frame": len(m), "reset": True})
                elif word == "@code":
                    addr, value = rest.split()
                    m.events.append({"frame": len(m), "addr": int(addr, 16), "size": 4, "value": int(value, 16),
                                     "code": True})
                elif word == "@write":
                    addr, size, value = rest.split()
                    m.events.append({"frame": len(m), "addr": int(addr, 16), "size": int(size),
                                     "value": int(value, 16), "code": False})
                else:
                    held = list(NOBODY)
                    parts = re.split(r"([1-4]):", rest)
                    if parts[0].strip():
                        raise ValueError(f"which controller is '{parts[0].strip()}'?")
                    for port, pad in zip(parts[1::2], parts[2::2]):
                        held[int(port) - 1] = _parse_pad(pad)
                    m.pads += [tuple(held)] * int(word)
            except (ValueError, BullpenError) as err:
                raise BullpenError(f"line {number} of the movie: {err}") from None
        return m

    def save(self, path: Path | str) -> Path:
        Path(path).write_text(self.dumps(), encoding="utf-8")
        return Path(path)

    @classmethod
    def load(cls, path: Path | str) -> "Movie":
        return cls.loads(Path(path).read_text(encoding="utf-8"))


def _runs(pads: Iterable[Pads]) -> list[tuple[int, Pads]]:
    out: list[tuple[int, Pads]] = []
    for p in pads:
        if out and out[-1][1] == p:
            out[-1] = (out[-1][0] + 1, p)
        else:
            out.append((1, p))
    return out


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m bullpen.movie",
                                 description="Play a movie from a fresh boot and check the game goes as it did.")
    ap.add_argument("movie", type=Path)
    ap.add_argument("--anyway", action="store_true", help="don't check it")
    ap.add_argument("--mark", type=int, metavar="FRAMES",
                    help="play it, then save it with a check every so many frames, to see where an edit or another "
                         "build first goes another way")
    ap.add_argument("--stats", type=Path, help="write the stat file as it stands at the end")
    args = ap.parse_args()
    from . import observe
    movie = Movie.load(args.movie)
    with movie.emulator() as pen:
        try:
            movie.play(pen, check=not args.anyway, check_every=args.mark or 0)
        except Desync as err:
            print(f"FAIL {args.movie}: {err}")
            sys.exit(1)
        print(f"{len(movie)} frames{'' if args.anyway else ', as before'}: {observe.look(pen).state.short()}")
        if args.stats:
            args.stats.write_text(json.dumps(pen.stats(), indent=1), encoding="utf-8")
    if args.mark:
        movie.save(args.movie)


if __name__ == "__main__":
    main()
