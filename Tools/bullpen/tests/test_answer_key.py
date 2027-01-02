"""The answer key has to pass a right stat file, and name the rule each kind of mistake breaks."""

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bullpen import answer_key  # noqa: E402


def runner(roster, start, end, out="None", at=None):
    if at is None:
        at = {"Force": start + 1, "Tag": start + 1, "Force Back": start}.get(out, 0)
    return {"Runner Roster Loc": roster, "Runner Initial Base": start, "Out Type": out, "Out Location": at,
            "Runner Result Base": end, "Steal": "None"}


def event(num, batter, result, outs, during, runners, balls=0, strikes=0, away=0, rbi=0):
    e = {"Event Num": num, "Inning": 1, "Half Inning": 0, "Away Score": away, "Home Score": 0,
         "Balls": balls, "Strikes": strikes, "Outs": outs, "Pitcher Roster Loc": 0,
         "Batter Roster Loc": batter, "RBI": rbi, "Num Outs During Play": during,
         "Result of AB": result, "Dead Ball Reason": "N/A",
         "Pitch": {"Star Pitch": 0, "Type of Swing": "None", "In Strikezone": 1}}
    e.update(runners)
    return e


POSITIONS = ("P", "C", "1B", "2B", "3B", "SS", "LF", "CF", "RF")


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
    for e in events:
        e["Catcher Roster Loc"] = 1
    sums = answer_key.box_score(events)
    for side, team in ((0, "Away"), (1, "Home")):
        for roster in range(9):
            mine = sums.get((side, roster), {})
            stat["Character Game Stats"][f"{team} Roster {roster}"] = {
                "CharID": "Mario",
                "Defensive Stats": {n: mine.get(n, 0) for n in answer_key.PITCHING},
                "Offensive Stats": {n.strip(): mine.get(n, 0) for n in answer_key.BATTING}}
            seen = {} if side == 0 else {"Batters Per Position": 3, "Batter Outs Per Position": 1}
            for name in ("Batters Per Position", "Batter Outs Per Position"):
                stat["Character Game Stats"][f"{team} Roster {roster}"]["Defensive Stats"][name] = \
                    [{POSITIONS[roster]: seen[name]}] if name in seen else []
    return stat


def right_log():
    def side(at_bats, total):
        return {"at_bats": at_bats, "runs": {"total": total}, "hits": {"total": 0}}
    return {"away": side([{"inning": 1, "roster": 0, "result": "Single", "rbi": 0},
                          {"inning": 1, "roster": 1, "result": "HR", "rbi": 2},
                          {"inning": 1, "roster": 2, "result": "Strikeout", "rbi": 0}], 2),
            "home": side([], 0xFFFF)}


class Positions(unittest.TestCase):
    def test_batters_and_outs_by_position(self):
        """The game's last batter counts, and a fielder has to be where the events say."""
        def seen(s, roster): return s["Character Game Stats"][f"Home Roster {roster}"]["Defensive Stats"]
        def last_batter_missed(s):
            for roster, position in enumerate(POSITIONS):
                seen(s, roster)["Batters Per Position"] = [{position: 2}]
        def split_between_two(s): seen(s, 3)["Batters Per Position"] = [{"2B": 2, "SS": 1}]
        def pitcher_and_catcher_swapped(s):
            seen(s, 0)["Batters Per Position"], seen(s, 1)["Batters Per Position"] = [{"C": 3}], [{"P": 3}]
        def lost_out(s): seen(s, 8)["Batter Outs Per Position"] = []
        for change, rule in ((last_batter_missed, "Batters"), (split_between_two, "Batters"),
                             (pitcher_and_catcher_swapped, "Batters"), (lost_out, "Batter Outs")):
            with self.subTest(change.__name__):
                stat = right_stat()
                change(stat)
                self.assertEqual({p.rule for p in answer_key.check(stat)}, {f"positions/{rule} Per Position"})


class AnswerKey(unittest.TestCase):
    def rules(self, change, log=None):
        stat = right_stat()
        change(stat)
        return {p.rule for p in answer_key.check(stat, log)}

    def test_an_out_is_at_a_base_its_kind_can_be_made_at(self):
        def wrong(start, out, at):
            e = event(0, 0, "None", 0, 1, {"Runner Batter": runner(0, 0, 0), "Runner 1B": runner(1, start, 255, out, at)})
            return "out-location" in {p.rule for p in answer_key.check_event(e)}
        for start, out, at in ((1, "Force", 2), (3, "Force", 4), (2, "Force Back", 2), (2, "Tag", 2), (2, "Tag", 4),
                               (0, "Tag", 1), (0, "Caught", 0), (0, "Strike-out", 0)):
            self.assertFalse(wrong(start, out, at), (start, out, at))
        for start, out, at in ((1, "Force", 1), (2, "Force Back", 3), (2, "Tag", 1), (0, "Tag", 0), (0, "Caught", 1),
                               (1, "Tag", 255), (1, "None", 1)):
            self.assertTrue(wrong(start, out, at), (start, out, at))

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

    def test_a_pickoff_credits_the_runners_who_took_a_base(self):
        def pickoff(start, end, steal, stolen, out="None"):
            def change(s):
                e = s["Events"][1]
                del e["Pitch"]
                s["Events"][2]["Pitch"]["Contact"] = {}   # the homer isn't a steal
                e["Runner 1B"] = {**runner(0, start, end, out), "Steal": steal}
                s["Character Game Stats"]["Away Roster 0"]["Offensive Stats"]["Bases Stolen"] = stolen
            return {r for r in self.rules(change) if r in ("pickoff-steal", "box/Bases Stolen")}
        self.assertEqual(pickoff(1, 2, "Normal", 1), set())
        self.assertEqual(pickoff(1, 1, "None", 0), set())
        self.assertEqual(pickoff(1, 255, "None", 0, "Tag"), set())
        self.assertEqual(pickoff(1, 2, "None", 1), {"pickoff-steal"})
        self.assertEqual(pickoff(1, 1, "Normal", 0), {"pickoff-steal"})
        self.assertEqual(pickoff(1, 2, "Normal", 0), {"box/Bases Stolen"})
        # Two bases for a pickoff thrown out of play aren't a steal, unless the game counted one
        self.assertEqual(pickoff(1, 3, "None", 0), set())
        self.assertEqual(pickoff(1, 3, "Normal", 1), set())
        self.assertEqual(pickoff(1, 3, "Normal", 0), {"box/Bases Stolen"})
        self.assertEqual(pickoff(1, 3, "None", 1), {"box/Bases Stolen"})
        self.assertEqual(pickoff(1, 4, "None", 1), {"pickoff-steal"})

    def test_only_a_finished_at_bat_that_is_no_double_play_has_rbi(self):
        def on(result, rbi):
            runners = {"Runner Batter": runner(0, 0, 0), "Runner 3B": runner(1, 3, 4)}
            return {p.rule for p in answer_key.check_event(event(0, 0, result, 0, 0, runners, rbi=rbi))}
        for result, rbi, wrong in (("None", 1, True), ("Ground ball double Play", 1, True), ("Out", 1, False),
                                   ("None", 0, False), ("Ground ball double Play", 0, False)):
            with self.subTest(result=result, rbi=rbi):
                self.assertEqual("rbi" in on(result, rbi), wrong)

    def test_a_missed_swing_is_a_strike(self):
        def missed_early_swing(s): s["Events"][1]["Pitch"]["In Strikezone"] = 0
        def missed_early_swing_at_strike_three(s): s["Events"][3]["Pitch"]["In Strikezone"] = 0
        def bunt_pulled_back(s):
            s["Events"][1]["Pitch"].update({"In Strikezone": 0, "Type of Swing": "Bunt"})
            s["Events"][2].update({"Strikes": 0, "Balls": 1})
        for change in (missed_early_swing, missed_early_swing_at_strike_three, bunt_pulled_back):
            with self.subTest(change.__name__):
                self.assertEqual(self.rules(change), {"swing"})

        def swing_out_of_the_zone(s): s["Events"][3]["Pitch"].update({"In Strikezone": 0, "Type of Swing": "Slap"})
        self.assertEqual(self.rules(swing_out_of_the_zone), set())

    def test_two_runners_can_have_the_same_last_base_when_the_winning_run_ends_the_play(self):
        def on(home):
            e = event(0, 3, "Single", 2, 0, {"Runner Batter": runner(3, 0, 1), "Runner 1B": runner(2, 1, 2),
                                             "Runner 2B": runner(1, 2, 2), "Runner 3B": runner(0, 3, 4)}, rbi=1)
            e.update({"Half Inning": 1, "Home Score": home, "Away Score": 1})
            return "one-per-base" in {p.rule for p in answer_key.check_event(e)}
        self.assertFalse(on(1))
        self.assertTrue(on(0))

    def test_only_runs_that_count_are_recorded_as_scoring_on_a_walk_off(self):
        def on(second_runner_ends, score=1, quitter="None"):
            e = event(0, 3, "Single", 1, 0, {"Runner Batter": runner(3, 0, 1), "Runner 2B": runner(1, 2, second_runner_ends),
                                             "Runner 3B": runner(0, 3, 4)}, rbi=1)
            e["Half Inning"] = 1
            stat = {"Events": [e], "Home Score": score, "Away Score": 0, "Quitter Team": quitter}
            return [p.rule for p in answer_key.check_walk_off(stat)]
        self.assertEqual(on(2), [])
        self.assertEqual(on(4), ["walk-off"])
        self.assertEqual(on(4, score=2), [])
        self.assertEqual(on(4, quitter="Home"), [])

    def test_the_games_log_catches_a_result_the_totals_agree_on(self):
        log = right_log()
        log["away"]["at_bats"][0]["result"] = "Error"
        self.assertEqual([p.rule for p in answer_key.check(right_stat(), log)], ["at-bat-log"])
        short = copy.deepcopy(right_log())
        short["away"]["at_bats"].pop()
        self.assertIn("at-bat-log", {p.rule for p in answer_key.check(right_stat(), short)})

    def test_a_dead_ball_has_its_reason(self):
        def wrong(change, reason):
            e = right_stat()["Events"][1]
            change(e)
            e["Dead Ball Reason"] = reason
            return "dead-ball" in {p.rule for p in answer_key.check_event(e)}

        def hit(primary):
            return lambda e: e["Pitch"].update({"Contact": {"Contact Result - Primary": primary}})
        self.assertFalse(wrong(hit("Foul"), "Foul Ball"))
        self.assertFalse(wrong(hit("Fair"), "N/A"))
        self.assertTrue(wrong(hit("Foul"), "N/A"))
        self.assertTrue(wrong(hit("Fair"), "Foul Ball"))

        def pickoff(start, end, steal="None"):
            def change(e):
                del e["Pitch"]
                e["Runner 1B"] = {**runner(0, start, end), "Steal": steal}
            return change
        self.assertFalse(wrong(pickoff(1, 3), "Ball Dead"))
        self.assertFalse(wrong(pickoff(1, 1), "N/A"))
        self.assertFalse(wrong(pickoff(1, 3, "Normal"), "N/A"))
        self.assertTrue(wrong(pickoff(1, 3), "N/A"))
        self.assertTrue(wrong(pickoff(3, 4), "N/A"))


if __name__ == "__main__":
    unittest.main()
