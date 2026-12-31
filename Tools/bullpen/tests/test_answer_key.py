"""The answer key has to pass a right stat file, and name the rule each kind of mistake breaks."""

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bullpen import answer_key  # noqa: E402


def runner(roster, start, end, out="None"):
    return {"Runner Roster Loc": roster, "Runner Initial Base": start, "Out Type": out,
            "Runner Result Base": end, "Steal": "None"}


def event(num, batter, result, outs, during, runners, balls=0, strikes=0, away=0, rbi=0):
    e = {"Event Num": num, "Inning": 1, "Half Inning": 0, "Away Score": away, "Home Score": 0,
         "Balls": balls, "Strikes": strikes, "Outs": outs, "Pitcher Roster Loc": 0,
         "Batter Roster Loc": batter, "RBI": rbi, "Num Outs During Play": during,
         "Result of AB": result, "Pitch": {"Star Pitch": 0}}
    e.update(runners)
    return e


def right_stat():
    """A single, a two-run homer after a strike, then a strikeout."""
    events = [
        event(0, 0, "Single", 0, 0, {"Runner Batter": runner(0, 0, 1)}),
        event(1, 1, "None", 0, 0, {"Runner Batter": runner(1, 0, 0), "Runner 1B": runner(0, 1, 1)}),
        event(2, 1, "HR", 0, 0, {"Runner Batter": runner(1, 0, 4), "Runner 1B": runner(0, 1, 4)},
              strikes=1, rbi=2),
        event(3, 2, "Strikeout", 0, 1, {"Runner Batter": runner(2, 0, 0, "Strike-out")}, away=2),
    ]
    stat = {"Events": events, "Away Score": 2, "Home Score": 0, "Quitter Team": "None",
            "Character Game Stats": {}}
    sums = answer_key.box_score(events)
    for side, team in ((0, "Away"), (1, "Home")):
        for roster in range(9):
            mine = sums.get((side, roster), {})
            stat["Character Game Stats"][f"{team} Roster {roster}"] = {
                "CharID": "Mario",
                "Defensive Stats": {n: mine.get(n, 0) for n in answer_key.PITCHING},
                "Offensive Stats": {n.strip(): mine.get(n, 0) for n in answer_key.BATTING}}
    return stat


def right_log():
    def side(at_bats, total):
        return {"at_bats": at_bats, "runs": {"total": total}, "hits": {"total": 0}}
    return {"away": side([{"inning": 1, "roster": 0, "result": "Single", "rbi": 0},
                          {"inning": 1, "roster": 1, "result": "HR", "rbi": 2},
                          {"inning": 1, "roster": 2, "result": "Strikeout", "rbi": 0}], 2),
            "home": side([], 0xFFFF)}


class AnswerKey(unittest.TestCase):
    def rules(self, change, log=None):
        stat = right_stat()
        change(stat)
        return {p.rule for p in answer_key.check(stat, log)}

    def test_a_right_file_passes(self):
        self.assertEqual(answer_key.check(right_stat(), right_log()), [])

    def test_a_swapped_fielder_is_marked(self):
        def check(place, who, swap, pitcher=0, catcher=1):
            events = right_stat()["Events"][:2]
            for e in events:
                e.update({"Pitcher Roster Loc": 0, "Catcher Roster Loc": 1})
            events[1].update({"Pitcher Roster Loc": pitcher, "Catcher Roster Loc": catcher})
            events[1]["Pitch"]["Contact"] = {"First Fielder": {
                "Fielder Roster Location": who, "Fielder Position": place, "Fielder Swap": swap}}
            return [p.rule for p in answer_key.check_swaps(events)]

        for right in (("P", 0, 0), ("P", 5, 1, 5), ("SS", 0, 1, 5), ("C", 1, 0), ("P", 1, 1, 1, 0), ("SS", 4, 0), ("SS", 4, 1)):
            with self.subTest(right=right):     # the last two: nothing says where the shortstop was before
                self.assertEqual(check(*right), [])
        for wrong in (("P", 0, 1), ("P", 5, 0, 5), ("SS", 0, 0, 5), ("C", 1, 1), ("P", 1, 0, 1, 0)):
            with self.subTest(wrong=wrong):
                self.assertEqual(check(*wrong), ["fielder-swap"])

    def test_box_score_adds_up(self):
        stat = right_stat()
        self.assertEqual(stat["Character Game Stats"]["Away Roster 1"]["Offensive Stats"]["Homeruns"], 1)
        self.assertEqual(stat["Character Game Stats"]["Home Roster 0"]["Defensive Stats"]["Runs Allowed"], 2)

    def test_each_mistake_names_its_rule(self):
        def lost_runner(s): s["Events"][0]["Runner Batter"]["Runner Result Base"] = 2
        def lost_out(s): s["Events"][3]["Num Outs During Play"] = 0
        def missing_event(s): del s["Events"][1]
        def wrong_batter(s): s["Events"][2]["Batter Roster Loc"] = 5
        def lost_run(s): s["Events"][2]["Runner 1B"]["Runner Result Base"] = 3
        def wrong_total(s): s["Character Game Stats"]["Away Roster 0"]["Offensive Stats"]["Hits"] = 0
        for change, rule in ((lost_runner, "runners"), (lost_out, "outs-runners"),
                             (missing_event, "event-number"), (wrong_batter, "batter"),
                             (lost_run, "home-run"), (wrong_total, "box/Hits")):
            with self.subTest(change.__name__):
                self.assertIn(rule, self.rules(change))

    def test_the_games_log_catches_a_result_the_totals_agree_on(self):
        log = right_log()
        log["away"]["at_bats"][0]["result"] = "Error"
        self.assertEqual([p.rule for p in answer_key.check(right_stat(), log)], ["at-bat-log"])
        short = copy.deepcopy(right_log())
        short["away"]["at_bats"].pop()
        self.assertIn("at-bat-log", {p.rule for p in answer_key.check(right_stat(), short)})


if __name__ == "__main__":
    unittest.main()
