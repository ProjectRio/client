"""What was happening at each output write: the situation behind each difference a compare finds.

From the base build's decoded stat file each event gets a set of tags (the inning, the outs, the
runners on, who bats, the result, the contact, the swing and pitch...). Each output write is then
tied to an event:
  HUD writes        by their Event Num ("12a" at the pitch, "12b" after the play)
  web payloads      ongoing_post and ongoing_update by the HUD write beside them; populate_db is
                    the whole game
  stat files        a key under Events/<n> is event n; the rest is the whole game

Taggers are a registry, so new tracking adds its own:

    @situations.tagger
    def throws(event, game):
        if ...: yield "throw to second"

A tagger gets the event (a jsondiff.Obj) and the Game (the stat file's top level and the events
around it) and yields tags.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from . import capture, games, jsondiff

Tagger = Callable[[Any, "Game"], Iterable[str]]
TAGGERS: list[Tagger] = []


def tagger(fn: Tagger) -> Tagger:
    TAGGERS.append(fn)
    return fn


def _get(obj, key, default=None):
    if isinstance(obj, jsondiff.Obj):
        return next((v for k, v in obj if k == key), default)
    return default


@dataclass
class Game:
    stat: Any                 # the decoded stat file
    events: list              # its Events
    index: int = 0            # the event being tagged

    def player(self, half: int) -> str:
        return str(_get(self.stat, "Away Player" if half == 0 else "Home Player", ""))


# ---- The taggers ----

@tagger
def _inning(ev, g: Game):
    inning, half = _get(ev, "Inning"), _get(ev, "Half Inning")
    if inning is not None:
        yield f"inning {inning}"
    if half in (0, 1):
        yield "top" if half == 0 else "bottom"
    outs = _get(ev, "Outs")
    if outs is not None:
        yield f"{outs} out" + ("" if outs == 1 else "s")


@tagger
def _batting(ev, g: Game):
    half = _get(ev, "Half Inning")
    if half in (0, 1):
        yield "CPU bats" if g.player(half) == "CPU" else "human bats"


@tagger
def _runners(ev, g: Game):
    on = [k.removeprefix("Runner ") for k, v in ev
          if k.startswith("Runner ") and k != "Runner Batter"
          and _get(v, "Runner Initial Base") in (1, 2, 3)] if isinstance(ev, jsondiff.Obj) else []
    yield "runners on " + ", ".join(sorted(on)) if on else "bases empty"


@tagger
def _result(ev, g: Game):
    r = _get(ev, "Result of AB")
    if r not in (None, "None", ""):
        yield f"AB: {r}"
    d = _get(ev, "Dead Ball Reason")
    if d not in (None, "N/A", "None", ""):
        yield f"dead ball: {d}"


@tagger
def _pitch(ev, g: Game):
    pitch = _get(ev, "Pitch")
    if pitch is None:
        yield "pickoff"     # an event with no pitch is a pickoff
        return
    for key, name in (("Pitch Type", "pitch"), ("Charge Type", "charge"), ("Type of Swing", "swing")):
        v = _get(pitch, key)
        if v not in (None, "None", "N/A", ""):
            yield f"{name}: {v}"
    if _get(pitch, "Star Pitch") not in (None, 0):
        yield "star pitch"
    contact = _get(pitch, "Contact")
    if contact is not None:
        for key, name in (("Contact Result - Primary", "contact"),
                          ("Contact Result - Secondary", "secondary"),
                          ("Type of Contact", "contact type")):
            v = _get(contact, key)
            if v not in (None, "None", "N/A", ""):
                yield f"{name}: {v}"


@tagger
def _running(ev, g: Game):
    if not isinstance(ev, jsondiff.Obj):
        return
    for k, v in ev:
        if not k.startswith("Runner "):
            continue
        if _get(v, "Steal") not in (None, "None"):
            yield "steal"
        if _get(v, "Out Type") not in (None, "None"):
            yield "runner out" if k != "Runner Batter" else "batter out"


@tagger
def _game_flow(ev, g: Game):
    if _get(ev, "Star Chance") not in (None, 0):
        yield "star chance"
    if g.index == 0:
        yield "first event"
    if g.index == len(g.events) - 1:
        yield "last event"


def tags(stat: Any) -> dict[int, list[str]]:
    """{Event Num: tags} for each event of a decoded stat file."""
    events = list(_get(stat, "Events", []) or [])
    out: dict[int, list[str]] = {}
    for i, ev in enumerate(events):
        g = Game(stat, events, i)
        found: list[str] = []
        for fn in TAGGERS:
            for t in fn(ev, g):
                if t not in found:
                    found.append(t)
        num = _get(ev, "Event Num", i)
        out[num if isinstance(num, int) else i] = found
    return out


def summary(stat: Any) -> dict[int, str]:
    """{Event Num: a one-line description}, e.g. "Top 3, 2 outs: Single"."""
    out = {}
    for i, ev in enumerate(_get(stat, "Events", []) or []):
        num = _get(ev, "Event Num", i)
        half = "Top" if _get(ev, "Half Inning") == 0 else "Bottom"
        what = _get(ev, "Result of AB")
        if what in (None, "None"):
            what = "pickoff" if _get(ev, "Pitch") is None else \
                _get(_get(_get(ev, "Pitch"), "Contact"), "Contact Result - Primary") or "pitch"
        outs = _get(ev, "Outs")
        out[num if isinstance(num, int) else i] = f"{half} {_get(ev, 'Inning')}, {outs} out" + \
            ("" if outs == 1 else "s") + f": {what}"
    return out


# ---- Tying writes to events ----

_HUD_EVENT = re.compile(r"^(\d+)([ab]?)$")


class Locator:
    """Ties a write of one run (stream, n-th write) and a path in it to an event of the game."""

    def __init__(self, writes: list[capture.Write]):
        self.by_stream = capture.streams(writes)
        self.hud_event: dict[int, int | None] = {}     # seq of a HUD write: its event
        for w in writes:
            if w.group == "hud":
                value, _ = jsondiff.parse(w.text)
                self.hud_event[w.seq] = self._hud_num(value)
        self.frames = {w.seq: w.frame for w in writes}

    @staticmethod
    def _hud_num(value) -> int | None:
        m = _HUD_EVENT.match(str(_get(value, "Event Num", "")))
        return int(m[1]) if m else None

    def event(self, stream: str, write: int | None, path: str) -> int | None:
        """The Event Num a difference is in, or None for the whole game."""
        group = stream.split("/", 1)[0]
        if group == "stat":
            m = re.match(r"^Events/(\d+)(/|$)", path)
            return int(m[1]) if m else None
        ws = self.by_stream.get(stream, [])
        if write is None or write >= len(ws):
            return None
        w = ws[write]
        if group == "hud":
            return self.hud_event.get(w.seq)
        if group == "web" and w.name in ("ongoing_post", "ongoing_update"):
            # The HUD write on the same frame (written just after), else the one before it
            same = [s for s in self.hud_event if self._frame(s) == w.frame]
            if same:
                return self.hud_event[min(same, key=lambda s: abs(s - w.seq))]
            before = [s for s in self.hud_event if s < w.seq]
            return self.hud_event[max(before)] if before else None
        return None

    def _frame(self, seq: int) -> int:
        return self.frames.get(seq, -1)


def for_run(writes: list[capture.Write]) -> tuple[Locator, dict[int, list[str]], dict[int, str]]:
    """The locator, each event's tags and each event's summary for one run (the base build's)."""
    stat = games.decoded_stat_file(writes)
    return Locator(writes), (tags(stat) if stat is not None else {}), \
        (summary(stat) if stat is not None else {})
