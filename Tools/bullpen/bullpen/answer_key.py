"""Check a stat file against what really happened, without another build to compare it with.

    python -m bullpen.answer_key <decoded stat file or run folder> ...

compare.py says when two builds disagree; this says when one is wrong, on any game, scripted or not.
There are two keys:

- The game's own record. The game keeps a log of every at bat (inning, batter, result, fielder, RBI)
  and a line score for its stats screens, neither of which the tracker reads. read_game_log() takes
  both from memory once the game is over.
- The rules. Outs, the count, runners, runs and batters have to follow from one event to the next,
  and the events have to add up to the game's own totals for each player.

Each problem names its rule, so one the tracker is known to break can be allowed by name.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path

from .msb import G_GAMELOGIC

# mssb-dtk include/static/UnknownHomes_Static.h
AT_BAT_LOG = 0x803532A8       # StatsTableEntryB[2 teams][100]
LINE_SCORE = 0x80353A90 + 8   # StatsScreenScores.scores[2], then .hits[2]: u16 total, byInning[18]
INNINGS = 18
RESULTS = ("None", "Strikeout", "Walk (BB)", "Walk (HBP)", "Out", "Caught line-drive", "Caught",
           "Single", "Double", "Triple", "HR", "Error", "Batter safe, throw elsewhere", "Bunt",
           "SacFly", "Ground ball double Play", "Foul catch")
HITS = ("Single", "Double", "Triple", "HR")
NOT_AT_BATS = ("Walk (BB)", "Walk (HBP)", "Bunt", "SacFly")   # updateStatsBasedOnABResult
RUNNERS = ("Runner Batter", "Runner 1B", "Runner 2B", "Runner 3B")
OUT, HOME = 255, 4


@dataclass
class Problem:
    rule: str
    message: str
    event: int | None = None

    def __str__(self) -> str:
        where = "" if self.event is None else f"event {self.event}: "
        return f"[{self.rule}] {where}{self.message}"


# ---- The game's own record ----

def read_game_log(pen) -> dict:
    """The at-bat log and line score of the game just played, by "away" and "home". Read it once the
    game is over (it stays until the next game starts)."""
    # g_GameLogic.homeTeamInd, which despite its name is the away team's: winningPitcher() gets a
    # team from it as homeTeamInd ^ winnerCd, and winnerCd is 0 when the away team wins
    away_team = pen.read(G_GAMELOGIC, 4)
    raw = pen.read_bytes(AT_BAT_LOG, 2 * 100 * 4)
    lines = pen.read_bytes(LINE_SCORE, 4 * 2 * (INNINGS + 1))
    out = {}
    for team in range(2):
        side = "away" if team == away_team else "home"
        at_bats = []
        for i in range(100):
            entry = raw[(team * 100 + i) * 4:][:4]
            packed = int.from_bytes(entry[:2], "big")
            if entry[3] == 0:   # no result: never filled in
                continue
            at_bats.append({"inning": packed >> 11, "slot": packed >> 7 & 0xF,
                            "fielder": packed >> 3 & 0xF, "rbi": packed & 7, "roster": entry[2],
                            "result": RESULTS[entry[3]] if entry[3] < len(RESULTS) else entry[3]})

        def line(n):
            values = [int.from_bytes(lines[(n * (INNINGS + 1) + i) * 2:][:2], "big")
                      for i in range(INNINGS + 1)]
            return {"total": values[0], "innings": [None if v == 0xFFFF else v for v in values[1:]]}
        out[side] = {"at_bats": at_bats, "runs": line(team), "hits": line(2 + team)}
    return out


def _side(event: dict) -> str:
    return "home" if event["Half Inning"] == 1 else "away"


def check_game_log(stat: dict, log: dict) -> list[Problem]:
    """The events against the game's at-bat log, at bat by at bat."""
    problems = []
    for side in ("away", "home"):
        events = [e for e in stat["Events"] if _side(e) == side and e["Result of AB"] != "None"]
        game = log[side]["at_bats"]
        if len(events) != len(game):
            problems.append(Problem("at-bat-log", f"{len(events)} {side} at bats, the game counted "
                                    f"{len(game)}"))
        for e, g in zip(events, game):
            mine = {"inning": e["Inning"], "roster": e["Batter Roster Loc"],
                    "result": e["Result of AB"], "rbi": e["RBI"]}
            wrong = [f"{k} {v}, the game has {g[k]}" for k, v in mine.items() if v != g[k]]
            if wrong:
                problems.append(Problem("at-bat-log", "; ".join(wrong), e["Event Num"]))
        score = stat["Home Score" if side == "home" else "Away Score"]
        if log[side]["runs"]["total"] not in (score, 0xFFFF):
            problems.append(Problem("final-score", f"{side} {score}, the game has "
                                    f"{log[side]['runs']['total']}"))
    return problems


# ---- The rules ----

def _runners(event: dict) -> list[tuple[str, dict]]:
    return [(k, event[k]) for k in RUNNERS if event.get(k)]


def _scored(event: dict) -> int:
    return sum(r["Runner Result Base"] == HOME for _, r in _runners(event))


def _outs(event: dict) -> int:
    return sum(r["Out Type"] != "None" for _, r in _runners(event))


def _took_base(runner: dict) -> bool:
    return runner["Out Type"] == "None" and runner["Runner Result Base"] > runner["Runner Initial Base"]


def _may_be_award(runner: dict) -> bool:
    """Whether a runner who didn't steal is where a throw out of play would put them: two bases on."""
    return (_took_base(runner) and runner["Steal"] == "None" and
            runner["Runner Result Base"] == min(runner["Runner Initial Base"] + 2, HOME))


def _home_too_late(event: dict, runner: dict) -> bool:
    """Whether they got home after a runner ahead of them had won the game. The game counts nothing they did."""
    ahead = sum(r["Runner Result Base"] == HOME and r["Runner Initial Base"] > runner["Runner Initial Base"]
                for _, r in _runners(event))
    return (runner["Runner Result Base"] == HOME and event["Half Inning"] == 1 and
            event["Home Score"] <= event["Away Score"] < event["Home Score"] + ahead)


def _left_on(event: dict) -> dict[int, int]:
    """Who stands on each base after the event, by base."""
    on = {}
    for key, r in _runners(event):
        if r["Out Type"] == "None" and 1 <= r["Runner Result Base"] <= 3 and \
                (key != "Runner Batter" or event["Result of AB"] != "None"):
            on[r["Runner Result Base"]] = r["Runner Roster Loc"]
    return on


def _on_base(event: dict) -> dict[int, int]:
    return {r["Runner Initial Base"]: r["Runner Roster Loc"] for k, r in _runners(event)
            if k != "Runner Batter"}


def _out_bases(runner: dict) -> range:
    """Where the runner's out can have been made, 0 if it isn't made at a base."""
    start = runner["Runner Initial Base"]
    return {"Force": range(start + 1, start + 2), "Force Back": range(start, start + 1),
            "Tag": range(max(start, 1), HOME + 1)}.get(runner["Out Type"], range(1))


def check_event(event: dict) -> list[Problem]:
    """What one event can get wrong by itself."""
    problems = []

    def bad(rule, message):
        problems.append(Problem(rule, message, event["Event Num"]))

    if not 0 <= event["Outs"] <= 2 or not 0 <= event["Strikes"] <= 2 or not 0 <= event["Balls"] <= 3:
        bad("count", f"{event['Outs']} out, {event['Balls']}-{event['Strikes']}")
    outs, listed = event["Num Outs During Play"], _outs(event)
    if outs != listed and event["Outs"] + max(outs, listed) <= 3:
        bad("outs-runners", f"{outs} outs during the play, but {listed} runners are out")
    places = Counter(r["Runner Result Base"] for _, r in _runners(event)
                     if r["Out Type"] == "None" and 1 <= r["Runner Result Base"] <= 3)
    # The game is over at the winning run, wherever the others are: a runner between bases still has the last
    # one they touched, which the runner behind them may have reached
    won = event["Half Inning"] == 1 and event["Home Score"] <= event["Away Score"] < event["Home Score"] + _scored(event)
    if event["Outs"] + outs < 3 and not won:
        for base, n in places.items():
            if n > 1:
                bad("one-per-base", f"{n} runners end on base {base}")
    for key, r in _runners(event):
        out, base = r["Out Type"] != "None", r["Runner Result Base"]
        # The tracker leaves a strikeout's batter at base 0, and puts every other out at 255
        if out != (base == OUT) and not (r["Out Type"] == "Strike-out" and base == 0):
            bad("runner-result", f"{key} has out type {r['Out Type']} and result base {base}")
        elif not out and base < r["Runner Initial Base"]:
            bad("runner-result", f"{key} went back from {r['Runner Initial Base']} to {base}")
        if r["Out Location"] not in _out_bases(r):
            bad("out-location", f"{key}, who started on {r['Runner Initial Base']}, has out type {r['Out Type']} "
                                f"at base {r['Out Location']}")
    if event["Result of AB"] == "HR" and _scored(event) != len(_runners(event)):
        bad("home-run", f"{_scored(event)} of {len(_runners(event))} runners scored")
    if event["Result of AB"] != "None" and event["RBI"] > _scored(event):
        bad("rbi", f"{event['RBI']} RBI with {_scored(event)} runs")
    # postPlayTrackStats: only an at bat that ends earns RBI, and a double play earns none
    if event["Result of AB"] in ("None", "Ground ball double Play") and event["RBI"]:
        bad("rbi", f"{event['RBI']} RBI on result {event['Result of AB']}")
    batter = event["Runner Batter"]
    if "Pitch" not in event and (batter["Out Type"] != "None" or batter["Runner Result Base"] != 0):
        bad("pickoff", f"nobody pitched, but the batter has out type {batter['Out Type']} and result base "
                       f"{batter['Runner Result Base']}")
    # A pitch thrown straight down the middle crosses the plate there. Only one that got past the batter says
    # where it crossed (a hit one keeps the last pitch's place), and some star pitches swerve by themselves
    pitch = event.get("Pitch", {})
    if pitch.get("DB") == 1 and "Contact" not in pitch and not pitch.get("Star Pitch") \
            and event["Result of AB"] != "Walk (HBP)" and abs(pitch["Ball Position - Strikezone"]) > 0.2:
        bad("db", f"a DB crossed the plate {pitch['Ball Position - Strikezone']} from the middle")
    if "Pitch" not in event:
        # The game credits a stolen base to each runner who ran to a later base on a pickoff, and to nobody
        # else (steal_pickoff_incrementSteal_runsStats). check_box_score judges what may be an award
        for key, r in _runners(event):
            ran = _took_base(r) and not _home_too_late(event, r)
            if key != "Runner Batter" and (r["Steal"] != "None") != ran and not _may_be_award(r):
                bad("pickoff-steal", f"{key} went from {r['Runner Initial Base']} to {r['Runner Result Base']} "
                                     f"with steal {r['Steal']}")
    reason = event["Dead Ball Reason"]
    contact = event.get("Pitch", {}).get("Contact")
    foul = bool(contact) and contact["Contact Result - Primary"] == "Foul"
    if foul != (reason == "Foul Ball"):
        bad("dead-ball", f"the ball is {'' if foul else 'not '}foul, but the dead ball reason is {reason}")
    if "Pitch" not in event and reason != "Ball Dead":
        # Only a ball thrown out of play moves a runner two bases on a pickoff without a steal, or being too late
        for key, r in _runners(event):
            if r["Out Type"] == "None" and r["Steal"] == "None" and key != "Runner Batter" and \
                    not _home_too_late(event, r) and \
                    r["Runner Result Base"] >= min(r["Runner Initial Base"] + 2, HOME):
                bad("dead-ball", f"{key} went from {r['Runner Initial Base']} to {r['Runner Result Base']} on a "
                                 f"pickoff with no steal, but the dead ball reason is {reason}")
    return problems


def check_sequence(events: list[dict], stat: dict | None = None) -> list[Problem]:
    """What has to follow from one event to the next, and to the final score."""
    problems = []
    for prev, e in zip(events, events[1:]):
        def bad(rule, message):
            problems.append(Problem(rule, message, e["Event Num"]))

        if e["Event Num"] != prev["Event Num"] + 1:
            bad("event-number", f"comes after event {prev['Event Num']}")
        before = (prev["Away Score"], prev["Home Score"])
        runs = _scored(prev)
        want = (before[0], before[1] + runs) if _side(prev) == "home" else (before[0] + runs, before[1])
        now = (e["Away Score"], e["Home Score"])
        if now != want:
            bad("score", f"the score is {now[0]}-{now[1]}, but event {prev['Event Num']} started "
                f"{before[0]}-{before[1]} and {runs} scored")
        outs = prev["Outs"] + prev["Num Outs During Play"]
        same_half = (e["Inning"], e["Half Inning"]) == (prev["Inning"], prev["Half Inning"])
        if not same_half:
            if outs < 3:
                bad("outs", f"the half inning changed after {outs} outs")
            if e["Outs"] or _on_base(e):
                bad("new-half", f"starts with {e['Outs']} outs and runners on {sorted(_on_base(e))}")
            follows = prev["Inning"] * 2 + prev["Half Inning"] + 1
            if e["Inning"] * 2 + e["Half Inning"] != follows:
                bad("innings", f"inning {e['Inning']} half {e['Half Inning']} after inning "
                    f"{prev['Inning']} half {prev['Half Inning']}")
            continue
        if outs != e["Outs"]:
            bad("outs", f"{e['Outs']} outs, but event {prev['Event Num']} left {outs}")
        if _left_on(prev) != _on_base(e):
            bad("runners", f"runners (base: roster) {_on_base(e)}, but event {prev['Event Num']} left "
                f"{_left_on(prev)}")
        if prev["Result of AB"] == "None":
            if e["Batter Roster Loc"] != prev["Batter Roster Loc"]:
                bad("batter", f"batter {e['Batter Roster Loc']} came up during batter "
                    f"{prev['Batter Roster Loc']}'s at bat")
            thrown = (e["Balls"] - prev["Balls"]) + (e["Strikes"] - prev["Strikes"])
            if thrown not in (0, 1) or e["Balls"] < prev["Balls"] or e["Strikes"] < prev["Strikes"]:
                bad("count", f"{e['Balls']}-{e['Strikes']} after {prev['Balls']}-{prev['Strikes']}")
        elif e["Balls"] or e["Strikes"]:
            bad("count", f"a new batter starts {e['Balls']}-{e['Strikes']}")
    if events and stat is not None and stat.get("Quitter Team") == "None":
        last = events[-1]
        runs = _scored(last)
        want = [last["Away Score"], last["Home Score"]]
        want[last["Half Inning"]] += runs
        final = [stat["Away Score"], stat["Home Score"]]
        # The game stops counting a walk-off at the winning run, so the runners can say more
        walk_off = last["Half Inning"] == 1 and final[1] > final[0]
        if final != want and not (walk_off and final[0] == want[0] and
                                  last["Home Score"] < final[1] <= want[1]):
            problems.append(Problem("score", f"the game ended {final[0]}-{final[1]}, but the last event "
                                    f"started {last['Away Score']}-{last['Home Score']} and {runs} scored",
                                    last["Event Num"]))
    return problems


def check_swaps(events: list[dict]) -> list[Problem]:
    """A fielder is marked as swapped when they aren't where they were as the last batter finished. The file
    says who pitched and caught on every event, so this judges anyone who was or is in those places."""
    problems = []
    last: dict[int, dict] = {}      # by half: the roster at P and C when the last batter finished
    for e in events:
        now = {e.get("Pitcher Roster Loc"): "P", e.get("Catcher Roster Loc"): "C"}
        before = last.get(e["Half Inning"])
        fielder = e.get("Pitch", {}).get("Contact", {}).get("First Fielder")
        if fielder and before is not None:
            who, place = fielder["Fielder Roster Location"], fielder["Fielder Position"]
            if (who in before or place in ("P", "C")) and fielder["Fielder Swap"] != int(before.get(who) != place):
                problems.append(Problem("fielder-swap", f"{place} {who} has swap {fielder['Fielder Swap']}, but played "
                                        f"{before.get(who, 'elsewhere')} for the last batter", e["Event Num"]))
        if e["Result of AB"] != "None":
            last[e["Half Inning"]] = now
    return problems


def _call(event: dict, following: dict | None) -> str | None:
    """"strike" or "ball" for a pitch nobody hit, by the result or the count after it. None if neither
    says: a hit by pitch, or a runner's out that ended the half inning."""
    pitch = event.get("Pitch")
    if not pitch or "Contact" in pitch:
        return None
    if event["Result of AB"] != "None":
        return {"Strikeout": "strike", "Walk (BB)": "ball"}.get(event["Result of AB"])
    if following is None or any(following[k] != event[k] for k in ("Inning", "Half Inning", "Batter Roster Loc")):
        return None
    if following["Strikes"] > event["Strikes"]:
        return "strike"
    return "ball" if following["Balls"] > event["Balls"] else None


def check_swings(events: list[dict]) -> list[Problem]:
    """A swing or a bunt that misses is a strike, and a pitch out of the zone is only a strike if the
    batter offered at it. An early swing at a pitch in the zone can't be told from a called strike."""
    problems = []
    for e, following in zip(events, [*events[1:], None]):
        call = _call(e, following)
        swing = e["Pitch"]["Type of Swing"] if call else None
        if call == "ball" and swing != "None":
            problems.append(Problem("swing", f"{swing} at a pitch that was called a ball", e["Event Num"]))
        if call == "strike" and swing == "None" and not e["Pitch"]["In Strikezone"]:
            problems.append(Problem("swing", "a strike out of the zone, but no swing", e["Event Num"]))
    return problems


def _pitcher_side(event: dict) -> int:
    return 1 - event["Half Inning"]


def box_score(events: list[dict]) -> dict[tuple[int, int], Counter]:
    """Each player's stats added up from the events, by (0 away or 1 home, roster spot)."""
    out: dict[tuple[int, int], Counter] = {}
    let_on: dict[int, int] = {}   # who pitched to each runner on base, by base
    half = None
    for e in events:
        if (e["Inning"], e["Half Inning"]) != half:
            half, let_on = (e["Inning"], e["Half Inning"]), {}
        batter = out.setdefault((e["Half Inning"], e["Batter Roster Loc"]), Counter())
        pitcher = out.setdefault((_pitcher_side(e), e["Pitcher Roster Loc"]), Counter())
        result = e["Result of AB"]
        pitch = e.get("Pitch")
        if pitch:
            pitcher["Pitches Thrown"] += 1
            pitcher["Star Pitches Thrown"] += bool(pitch["Star Pitch"])
        pitcher["Outs Pitched"] += e["Num Outs During Play"]
        # A run counts against whoever let the runner on (postPitchStatUpdating), which is nobody for
        # the runners a HUD file puts on base
        after = {}
        for key, r in _runners(e):
            by = e["Pitcher Roster Loc"] if key == "Runner Batter" else let_on.get(r["Runner Initial Base"])
            if by is None or r["Out Type"] != "None":
                continue
            if r["Runner Result Base"] == HOME:
                out.setdefault((_pitcher_side(e), by), Counter())["Runs Allowed"] += 1
            elif r["Runner Result Base"] and (key != "Runner Batter" or result != "None"):
                after[r["Runner Result Base"]] = by
        let_on = after
        if result == "None":
            continue
        pitcher["Batters Faced"] += 1
        pitcher["Hits Allowed"] += result in HITS
        pitcher["HRs Allowed"] += result == "HR"
        pitcher["Strikeouts"] += result == "Strikeout"
        pitcher["Batters Walked"] += result == "Walk (BB)"
        pitcher["Batters Hit"] += result == "Walk (HBP)"
        batter["At Bats"] += result not in NOT_AT_BATS
        batter["Hits"] += result in HITS
        batter["RBI"] += e["RBI"]
        for name, of in (("Singles", "Single"), ("Doubles", "Double"), ("Triples", "Triple"),
                         ("Homeruns", "HR"), ("Successful Bunts", "Bunt"), ("Sac Flys", "SacFly"),
                         ("Strikeouts", "Strikeout"), ("Walks (4 Balls)", "Walk (BB)"),
                         ("Walks (Hit)", "Walk (HBP)")):
            batter[f"{name} "] += result == of   # the space keeps a batter's strikeouts apart
    return out


PITCHING = ("Batters Faced", "Runs Allowed", "Batters Walked", "Batters Hit", "Hits Allowed",
            "HRs Allowed", "Pitches Thrown", "Strikeouts", "Star Pitches Thrown", "Outs Pitched")
BATTING = ("At Bats", "Hits", "RBI", "Singles ", "Doubles ", "Triples ", "Homeruns ",
           "Successful Bunts ", "Sac Flys ", "Strikeouts ", "Walks (4 Balls) ", "Walks (Hit) ")


def check_positions(stat: dict) -> list[Problem]:
    """The batters and outs each fielder saw at each position against the events. Those only name the
    pitcher and catcher, so the other seven are checked by their totals."""
    problems = []
    for side, team in ((0, "Away"), (1, "Home")):
        events = [e for e in stat["Events"] if _pitcher_side(e) == side]
        finished = [e for e in events if e["Result of AB"] != "None"]
        outs = sum(e["Num Outs During Play"] for e in events)

        def seen(name: str, want: int) -> list[Counter]:
            """Each fielder's counts, after checking that everyone and every position saw them all."""
            counts = [sum(map(Counter, stat["Character Game Stats"][f"{team} Roster {r}"]["Defensive Stats"][name]),
                          Counter()) for r in range(9)]
            wrong = {f"{team} {r}": n for r, c in enumerate(counts) if (n := sum(c.values())) != want}
            wrong = wrong or {f"{team} {position}": n for position, n in sum(counts, Counter()).items() if n != want}
            if wrong:
                problems.append(Problem(f"positions/{name}", f"the events have {want}, but " +
                                        ", ".join(f"{who} has {n}" for who, n in wrong.items())))
            return counts

        seen("Batter Outs Per Position", outs)
        batters = seen("Batters Per Position", len(finished))
        for position, key in (("P", "Pitcher Roster Loc"), ("C", "Catcher Roster Loc")):
            want, mine = Counter(e[key] for e in finished), {r: c[position] for r, c in enumerate(batters) if c[position]}
            if mine != want and sum(mine.values()) == len(finished):
                problems.append(Problem("positions/Batters Per Position", f"{team} {position} by roster spot is "
                                        f"{mine}, but the events have {dict(want)}"))
    return problems


def memory_gone(stat: dict) -> bool:
    """The console was reset, so the game's score and totals were already wiped when the tracker read
    them for the stat file: pitches were thrown, but the game counts none."""
    return (any(e.get("Pitch") for e in stat["Events"]) and stat.get("Quitter Team") == "None" and
            not any(p["Defensive Stats"]["Pitches Thrown"] for p in stat["Character Game Stats"].values()))


def walked_off(stat: dict) -> bool:
    last = stat["Events"][-1] if stat["Events"] else None
    return bool(last) and stat.get("Quitter Team") == "None" and last["Half Inning"] == 1 and \
        stat["Home Score"] > stat["Away Score"]


def check_box_score(stat: dict) -> list[Problem]:
    """The events' sums against the totals the game keeps for each player."""
    problems = []
    sums = box_score(stat["Events"])
    if walked_off(stat):
        # The game is over at the winning run, so it doesn't count an out made on the same play
        last = stat["Events"][-1]
        pitcher = (_pitcher_side(last), last["Pitcher Roster Loc"])
        team = "Home" if pitcher[0] else "Away"
        counted = stat["Character Game Stats"][f"{team} Roster {pitcher[1]}"]["Defensive Stats"]["Outs Pitched"]
        if counted == sums[pitcher]["Outs Pitched"] - last["Num Outs During Play"]:
            sums[pitcher]["Outs Pitched"] = counted
    for side, team in ((0, "Away"), (1, "Home")):
        for roster in range(9):
            player = stat["Character Game Stats"][f"{team} Roster {roster}"]
            mine = sums.get((side, roster), Counter())
            for kind, names in (("Defensive Stats", PITCHING), ("Offensive Stats", BATTING)):
                for name in names:
                    total = player[kind][name.strip()]
                    if mine[name] != total:
                        problems.append(Problem(f"box/{name.strip()}", f"{team} {roster} "
                                                f"({player['CharID']}) {name.strip()}: the events add "
                                                f"up to {mine[name]}, the game counted {total}"))
    # The game has more rules for a steal on a pitch, so those only say how many there could be
    stolen, awarded, on_pitches = Counter(), Counter(), Counter()
    for e in stat["Events"]:
        for key, r in _runners(e):
            if key == "Runner Batter":
                continue
            who = (e["Half Inning"], r["Runner Roster Loc"])
            if "Pitch" in e:
                on_pitches[who] += r["Steal"] != "None" or ("Contact" not in e["Pitch"] and _took_base(r))
            else:
                stolen[who] += r["Steal"] != "None" and _took_base(r)
                awarded[who] += _may_be_award(r) and not _home_too_late(e, r)
    for who in stolen:
        side, roster = who
        if not stolen[who] and not awarded[who]:
            continue
        player = stat["Character Game Stats"][f"{'Home' if side else 'Away'} Roster {roster}"]
        total = player["Offensive Stats"]["Bases Stolen"]
        if total < stolen[who] or (awarded[who] and total > stolen[who] + on_pitches[who]):
            problems.append(Problem("box/Bases Stolen", f"{'Home' if side else 'Away'} {roster} "
                                    f"({player['CharID']}) stole on {stolen[who]} pickoffs and at most "
                                    f"{on_pitches[who]} pitches, the game counted {total} stolen bases"))
    return problems


def check(stat: dict, log: dict | None = None) -> list[Problem]:
    """Everything wrong with a decoded stat file, given the game's own log when there is one."""
    events = stat["Events"]
    problems = [p for e in events for p in check_event(e)]
    gone = memory_gone(stat)
    problems += check_sequence(events, None if gone else stat)
    problems += check_swaps(events)
    problems += check_swings(events)
    problems += [] if gone else check_box_score(stat)
    problems += check_positions(stat)   # the tracker counts these itself, so a reset leaves them
    if log is not None:
        problems += check_game_log(stat, log)
    return problems


def check_text(text: str, log: dict | None = None) -> list[Problem]:
    """check() of a stat file as written, which may not be JSON at all (a number that's nan)."""
    try:
        stat = json.loads(text)
    except ValueError as e:
        line = text.splitlines()[e.lineno - 1].strip() if isinstance(e, json.JSONDecodeError) and text else ""
        return [Problem("json", f"the stat file can't be read: {line or e}")]
    return check(stat, log)


def check_run(run_dir: Path) -> list[Problem]:
    """A run's last stat file, with game_log.json beside its capture folder if it's there. Nothing
    to check in a run that wrote none, such as a practice mode's."""
    run_dir = Path(run_dir)
    files = [f for pattern in ("*stat_decoded.*.json", "decoded.2*.json", "*stat_crash.decode.*.json")
             for f in sorted(run_dir.rglob(pattern))[-1:]]
    if not files:
        return []
    log = run_dir / "game_log.json"
    return check_text(files[0].read_text(encoding="utf-8"), json.loads(log.read_text()) if log.exists() else None)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+", type=Path)
    ap.add_argument("--allow", action="append", default=[], help="a rule to leave out")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    found = 0
    for path in a.paths:
        problems = check_run(path) if path.is_dir() else check(json.loads(path.read_text()))
        problems = [p for p in problems if p.rule not in a.allow]
        found += len(problems)
        if a.json:
            print(json.dumps({"path": str(path), "problems": [asdict(p) for p in problems]}))
            continue
        print(f"{'FAIL' if problems else 'ok'}  {path}")
        for p in problems:
            print(f"      {p}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
