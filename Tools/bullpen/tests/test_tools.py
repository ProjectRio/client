"""The parts of Bullpen that decide what a run means, without an emulator."""

import json
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bullpen import answer_key, capture, compare, cover, explore, games, shrink, test, upload  # noqa: E402


def game(**fields):
    return games.Game("a_game", "", [{"do": "take"}], **fields)


def write(group, name, value, seq=0):
    text = value if isinstance(value, str) else json.dumps(value)
    return capture.Write(seq=seq, frame=0, group=group, name=name, text=text)


class UnreadableStatFile(unittest.TestCase):
    def test_says_which_line(self):
        problems = answer_key.check_text('{\n "Fielder Position - X": nan\n}')
        self.assertEqual([(p.rule, '"Fielder Position - X": nan' in p.message) for p in problems], [("json", True)])


class KnownBugs(unittest.TestCase):
    KNOWN = [{"rule": "score", "about": "a bug", "random": r"^score: .*\| pickoff"},
             {"rule": "web", "about": "a site bug"}]

    def test_a_known_bug_is_not_a_new_problem(self):
        new, seen = games.known_problems(game(known=self.KNOWN), [("score", "x")])
        self.assertEqual((new, seen), ([], ["a bug"]))

    def test_anything_else_is(self):
        new, _ = games.known_problems(game(known=self.KNOWN), [("score", "x"), ("runners", "y")])
        self.assertEqual(new, ["[runners] y"])

    def test_a_fixed_bug_has_to_be_taken_off_the_list(self):
        new, seen = games.known_problems(game(known=self.KNOWN), [])
        self.assertEqual(seen, [])
        self.assertIn("no longer seen", new[0])

    def test_the_site_and_the_tracker_are_apart(self):
        new, seen = games.known_problems(game(known=self.KNOWN), [("web", "x")], web=True)
        self.assertEqual((new, seen), ([], ["a site bug"]))

    def test_random_failures_are_matched_by_the_play(self):
        kept = [game(known=self.KNOWN)]
        self.assertEqual(games.explained("score: 1-0 | pickoff, stealing", kept), "a bug")
        self.assertIsNone(games.explained("score: 1-0 | Single", kept))

    def test_every_kept_game_that_is_wrong_says_why(self):
        for g in games.load_all():
            for known in g.known:
                self.assertTrue(known["about"], g.name)
            self.assertEqual(g.name.startswith("wrong_"), any(k["rule"] != "web" for k in g.known), g.name)


class OneRun(unittest.TestCase):
    @staticmethod
    def ids(*named):
        """Writes with game ids, as the tracker makes them: "a" in a HUD, "A" as a's stat file."""
        return [write("stat" if n.isupper() else "hud",
                      f"decoded.20260101T000000_P1-Vs-P2_{n.lower() * 12}.json" if n.isupper() else "decoded.hud.json",
                      {"GameID": n.lower() * 12}, i) for i, n in enumerate(named)]

    def mixed(self, *named):
        return any("different game ids" in p for p in compare.run_problems(self.ids(*named)))

    def test_one_game_after_another_is_fine(self):
        self.assertFalse(self.mixed("a", "a", "A", "b", "B"))

    def test_an_id_that_changes_during_a_game_is_not(self):
        self.assertTrue(self.mixed("a", "b", "B"))
        self.assertTrue(self.mixed("a", "A", "b", "a"))


class Shrinking(unittest.TestCase):
    def test_kinds_leave_out_the_particulars(self):
        a = shrink.kind("score: the game ended 1-0, but event 3 (Mario) scored | pickoff")
        b = shrink.kind("score: the game ended 12-7, but event 41 (Dry Bones) scored | pickoff")
        self.assertEqual(a, b)
        self.assertNotEqual(a, shrink.kind("score: the game ended 1-0, but event 3 (Mario) scored | Single"))

    def test_every_smaller_plan_is_different(self):
        plan = [{"do": "at_bat", "pitch": "slider", "steal": True, "field": {"inputs": [[5, ["A"]]]}}, {"do": "take"}]
        smaller = list(shrink.smaller_steps(plan))
        self.assertIn([plan[1]], smaller)
        self.assertNotIn(plan, smaller)


class Covering(unittest.TestCase):
    def test_the_play_that_reaches_the_most_comes_first(self):
        def t(*targets, **kw):
            return explore.Try({}, [{"do": "take"}], targets=list(targets), **kw)
        most, rest, wrong = t("a", "b", "e"), t("b", "c"), t("a", "b", "c", "d", problems=["x"])
        picked = cover.pick([rest, wrong, most], {"z"})
        self.assertEqual({frozenset(new) for _, new in picked}, {frozenset("abe"), frozenset("c")})
        self.assertNotIn(wrong, [p for p, _ in picked])

    def test_the_team_at_bat_is_behind_in_a_last_inning(self):
        for half, sign in (("top", 1), ("bottom", -1)):
            first = cover.ending({"half": half, "inning": 1, "lead": 0})[0]
            self.assertEqual((first["inning"], first["lead"] * sign > 0), (3, True))


class WhatChanged(unittest.TestCase):
    def test_a_digest_follows_the_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "a.txt"
            f.write_text("one")
            before = test.digest(Path(tmp))
            self.assertEqual(before, test.digest(Path(tmp)))
            f.write_text("two")
            self.assertNotEqual(before, test.digest(Path(tmp)))

    def test_playing_depends_on_the_drivers_and_not_on_the_tests(self):
        behind = {p.stem for p in test.code_behind("games")}
        self.assertLessEqual({"games", "play", "batting", "fielding", "client", "answer_key", "netplay"}, behind)
        self.assertFalse({"test", "upload", "explore"} & behind)

    def test_what_passed_is_remembered_until_it_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = test.Memory(Path(tmp) / "passed.json", forget=False)
            memory.save("game x", "key")
            again = test.Memory(Path(tmp) / "passed.json", forget=False)
            self.assertTrue(again.passed("game x", "key"))
            self.assertFalse(again.passed("game x", "other"))
            self.assertFalse(test.Memory(Path(tmp) / "passed.json", forget=True).passed("game x", "key"))
            memory.save("game x", None)
            self.assertFalse(memory.passed("game x", "key"))


class Uploads(unittest.TestCase):
    def test_numbers_from_the_site_may_lose_a_little(self):
        self.assertTrue(upload._same((1.0000001, 2), [1.0, 2]))
        self.assertFalse(upload._same(1.01, 1.0))
        self.assertFalse(upload._same(None, 1.0))


class Lag(unittest.TestCase):
    def test_datagrams_are_passed_on_late_and_it_stops_with_its_input(self):
        with (socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as far,
              socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as near):
            far.bind(("127.0.0.1", 0))
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as free:
                free.bind(("127.0.0.1", 0))
                port = free.getsockname()[1]
            lag = subprocess.Popen([sys.executable, "-m", "bullpen.lag", str(port), str(far.getsockname()[1]), "30"],
                                   stdin=subprocess.PIPE, cwd=Path(__file__).resolve().parents[1])
            try:
                far.settimeout(0.2)
                near.settimeout(5)
                for _ in range(50):     # until it's listening
                    near.sendto(b"there?", ("127.0.0.1", port))
                    try:
                        _, back = far.recvfrom(100)
                        break
                    except TimeoutError:
                        pass
                sent = time.perf_counter()
                far.sendto(b"pong", back)
                self.assertEqual(near.recvfrom(100)[0], b"pong")
                self.assertGreaterEqual(time.perf_counter() - sent, 0.029)
            finally:
                lag.communicate(timeout=5)
            self.assertEqual(lag.returncode, 0)


if __name__ == "__main__":
    unittest.main()
