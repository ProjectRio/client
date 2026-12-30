"""Plays for the testing targets random play hardly ever reaches, each from the rule in the game's
own code (mssb-dtk) that makes it. explore.py --aimed tries them all.

Each entry is a situation (hud.boot_hud's arguments) and plans to try from it. The targets each one
is for are only a note: what a try reaches is worked out the same way as for any other.
"""

from __future__ import annotations

from typing import Iterable, Iterator

TOP = dict(innings_selected=3, inning=3, half="top", lead=3, home_player="Bullpen 2")


def _hit(direction: int, launch: int, power: int, field: dict | None = None, *, swing: dict | None = None,
         **step) -> dict:
    return {"do": "at_bat", "pitch": "change-up", "swing": {"aim": 100, "hit": [direction, launch, power], **(swing or {})},
            "field": field or {"inputs": []}, **step}


def _grid(directions: Iterable[int], launches: Iterable[int], powers: Iterable[int], fields: Iterable[dict], **step):
    return [[_hit(d, v, p, f, **step)] for d in directions for v in launches for p in powers for f in fields]


NOBODY = {"inputs": []}
FIRST = {"throw_to": "FIRST"}


def aimed() -> Iterator[tuple[str, dict, list[list[dict]]]]:
    # running_atBatSteals_checkForPerfect: Y 1 to 14 frames before the windup's 15th is perfect
    yield ("steals", dict(TOP, outs=0, runners="1"),
           [[{"do": "at_bat", "pitch": "curve", "steal": n}] for n in (2, 6, 10, 20, 30, 40, 50)])
    # calculateHitVariables: a star swing, fully charged, with five stars; it fails off a contact that isn't
    # perfect (aim off centre)
    yield ("moonshot", dict(TOP, outs=0, runners="none", stars=(5, 5), batter=0),
           [[{"do": "at_bat", "pitch": "curve", "swing": {"kind": "charge", "star": True, "contact_frame": f, "aim": a},
              "field": NOBODY}] for f in (4, 6) for a in (100, 60, 150)])
    # updateVariablesPostCatch: a Mario or Luigi star hit knocks out whoever catches it; Wario's and Waluigi's
    # split into three
    for captain, slot in (("Mario", 0), ("Luigi", 1)):
        yield (f"{captain.lower()}_star", dict(TOP, outs=0, runners="none", stars=(5, 5), batter=slot, captains=(slot, 0)),
               [[_hit(d, 60, 150, f, swing={"star": True})] for d in (0x2C0, 0x400, 0x540)
                for f in (FIRST, {"throw_to": None})])
    for captain, slot in (("Wario", 2), ("Waluigi", 3)):
        yield (f"{captain.lower()}_star", dict(TOP, half="bottom", lead=-3, outs=0, runners="none", stars=(5, 5),
                                               batter=slot, captains=(0, slot)),
               [[_hit(d, v, 150, f, swing={"star": True})] for d in (0x2C0, 0x400, 0x540) for v in (60, 200)
                for f in (FIRST, {"throw_to": None})])
    # checkForInfieldFly (ball_physics.c): runners on first and second, under two out, a pop-up 120 frames up
    # that lands within 30 of the mound. Nobody goes for it, so the batter is out without a catch
    yield ("infield_fly", dict(TOP, outs=0, runners="1,2"),
           _grid((0x300, 0x400, 0x500), (850, 950, 1000), (90, 120), (NOBODY, {"inputs": [[1, [], [128, 0]], [400, []]]})))
    # relatedToGroundRuleDouble: over the wall on a bounce; dead once a fielder has thrown it
    for stadium in range(6):
        yield (f"over_the_wall_{stadium}", dict(TOP, outs=0, runners="1", stadium=stadium),
               _grid((0x210, 0x300, 0x400, 0x5F0), (90, 160), (200, 250), (NOBODY,)))
    # playResultCode SAC_FLY_SCORED, and base hits run out
    yield ("sac_fly", dict(TOP, outs=0, runners="3"),
           _grid((0x2C0, 0x400, 0x540), (260, 340), (120, 160), ({"throw_to": "HOME"}, {"throw_to": "SECOND"}),
                 run=[[32, ["X"]], [36, []], [70, ["X"]], [74, []], [222, ["Y"]], [600, []]]))
    yield ("triple", dict(TOP, outs=0, runners="none"),
           _grid((0x210, 0x230, 0x5D0, 0x5F0), (110, 180), (150, 200), (NOBODY,), run=[[5, ["Y"]], [600, []]]))
    # Three strikes, four balls and a hit batter, with the bases full
    yield ("counts", dict(TOP, outs=1, runners="1,2,3", balls=3, strikes=2),
           [[{"do": "at_bat", "pitch": "curve", "curve": c,
              "before": {"pitcher": [[p], 60], "batter": [[b], n]}}]
            for c in ("left", "right") for p in ("LEFT", "RIGHT") for b in ("LEFT", "RIGHT") for n in (10, 60)])
    # The third out on the bases, so the same batter leads off next inning
    yield ("caught_leaving", dict(TOP, inning=2, outs=2, runners="1", lead=0),
           [[{"do": "at_bat", "pickoff": "FIRST", "steal": s, "field": {"inputs": [[n, ["A"], [128, 255]], [n + 5, []]]}},
             {"do": "at_bat", "pitch": "curve"}] for s in (True, False) for n in (10, 30, 45)])
    # Caught in a wall jump or against the wall
    yield ("at_the_wall", dict(TOP, outs=0, runners="none"),
           [[_hit(d, v, p, {"throw_to": None})] for d in (0x280, 0x340, 0x400, 0x4C0, 0x580)
            for v, p in ((360, 170), (400, 180), (440, 190), (330, 190))])
    # Forced out going back: a caught fly with the runner already gone
    yield ("force_back", dict(TOP, outs=0, runners="1"),
           _grid((0x260, 0x400), (120, 260), (110, 150), (FIRST,), steal=True, run=[[1, ["Y"]], [200, []]]))
