"""The parts of Bullpen that decide what a run means, without an emulator."""

import json
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bullpen import answer_key, capture, client, compare, cover, explore, games, saved, shrink, summary, test, upload  # noqa: E402


def game(**fields):
    return games.Game("a_game", "", [{"do": "take"}], **fields)


def write(group, name, value, seq=0):
    text = value if isinstance(value, str) else json.dumps(value)
    return capture.Write(seq=seq, frame=0, group=group, name=name, text=text)


class UnreadableStatFile(unittest.TestCase):
    def test_says_which_line(self):
        problems = answer_key.check_text('{\n "Fielder Position - X": nan\n}')
        self.assertEqual([(p.rule, '"Fielder Position - X": nan' in p.message) for p in problems], [("json", True)])


class LostFielder(unittest.TestCase):
    """A number the tracker wrote as nan: the file is wrong, but the play in it can still be told."""
    TEXT = '{"Events": [{"Result of AB": "Caught", "X": %s, "Name": "nan, inf"}]}'

    def missed(self, number):
        expect = [{"event": {"Result of AB": "Caught", "X": None, "Name": "nan, inf"}}]
        return games.check_expectations(game(expect=expect), [write("stat", "decoded.x.json", self.TEXT % number)])

    def test_the_play_is_still_seen(self):
        for number in ("nan", "-nan(ind)", "inf", "null"):
            self.assertEqual(self.missed(number), [], number)

    def test_a_number_is_not_lost(self):
        self.assertEqual(len(self.missed("1.5")), 1)


class StraightDownTheMiddle(unittest.TestCase):
    def problems(self, **pitch):
        runner = {"Out Type": "None", "Runner Result Base": 0, "Runner Initial Base": 0, "Steal": "None",
                  "Out Location": 0}
        event = {"Event Num": 0, "Result of AB": "None", "RBI": 0, "Outs": 0, "Balls": 0, "Strikes": 0,
                 "Num Outs During Play": 0, "Dead Ball Reason": "N/A", "Runner Batter": runner,
                 "Half Inning": 0, "Away Score": 0, "Home Score": 0,
                 "Pitch": {"DB": 1, "Star Pitch": 0, "Ball Position - Strikezone": 0.01, **pitch}}
        return [p.rule for p in answer_key.check_event(event)]

    def test_a_db_that_curved_is_wrong(self):
        self.assertEqual(self.problems(**{"Ball Position - Strikezone": -2.1}), ["db"])

    def test_these_are_not(self):
        self.assertEqual(self.problems(), [])
        for pitch in ({"DB": 0}, {"Star Pitch": 1}, {"Contact": {}}):
            self.assertNotIn("db", self.problems(**{"Ball Position - Strikezone": -2.1, **pitch}))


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

    def test_a_run_of_the_base_is_used_again_until_something_behind_it_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for name in ("build", "disc"):
                (tmp / name).write_text(name)
            (tmp / "a game").mkdir()
            game = games.Game("a game", "", [{"do": "at_bat"}], folder=tmp / "a game")
            played = []

            def play(g, binary, out_dir, label):
                run = games.Run(g.name, label, out_dir / label / "capture", out_dir / label / "user", 3.0)
                run.capture_dir.mkdir(parents=True, exist_ok=True)
                (run.capture_dir / "said").write_text("played")
                played.append(g.name)
                run.error = error
                return run

            def record():
                runs = saved.SavedRuns(tmp / "build", tmp / "saved")
                run = runs.record(game, tmp / "out", "base")
                self.assertEqual((run.capture_dir / "said").read_text(), "played")
                return runs.reused
            with mock.patch.object(saved.games, "record", play), \
                    mock.patch.object(saved.games, "check_expectations", return_value=[]), \
                    mock.patch.object(saved, "_default_iso", return_value=tmp / "disc"), \
                    mock.patch.object(games.Run, "writes", return_value=[]):
                error = "it didn't start"
                self.assertEqual([record(), record()], [0, 0])      # a failed run isn't kept
                error = None
                self.assertEqual([record(), record()], [0, 1])
                game.plan.append({"do": "at_bat"})
                self.assertEqual([record(), record()], [0, 1])
                (tmp / "build").write_text("another build")
                self.assertEqual([record(), record()], [0, 1])
                with mock.patch.object(saved, "_play_code", return_value=["other code"]):
                    self.assertEqual(record(), 0)
            self.assertEqual(len(played), 6)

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
                while True:
                    try:
                        answer, _ = near.recvfrom(100)
                        break
                    except ConnectionResetError:    # Windows says here that nothing took an early "there?"
                        pass
                self.assertEqual(answer, b"pong")
                self.assertGreaterEqual(time.perf_counter() - sent, 0.029)
            finally:
                lag.communicate(timeout=5)
            self.assertEqual(lag.returncode, 0)


class Summary(unittest.TestCase):
    def check(self, text):
        return summary.read_check("a check", text)

    def test_counts_and_passes(self):
        c = self.check("PASS one\nSAME two\n      a detail\nPASS  three\nexit 0\n")
        self.assertEqual((c.result, c.passed, c.failed), ("Passed", 3, 0))

    def test_a_failure_is_named(self):
        c = self.check("PASS one\nDIFF two\nexit 1\n")
        self.assertEqual((c.result, c.passed, c.failed, c.failures), ("Failed", 1, 1, ["two"]))

    def test_a_run_that_stopped_partway_isnt_a_pass(self):
        self.assertEqual(self.check("PASS one\n").result, "Not finished")
        self.assertEqual(self.check("PASS one\nTraceback (most recent call last):\nexit 1\n").result, "Failed")
        self.assertEqual(self.check("exit 0\n").result, "No results")

    def test_pytest(self):
        c = self.check("FAILED tests/test_a.py::B::test_c - Error\n1 failed, 89 passed, 1 warning in 2.0s\nexit 1\n")
        self.assertEqual((c.result, c.passed, c.failed), ("Failed", 89, 1))
        self.assertEqual(c.failures, ["tests/test_a.py::B::test_c - Error"])

    def test_bullpen_test(self):
        c = self.check("ok    unit tests  90 tests  (2.0 s)\nskip  upload      no Postgres  (0.0 s)\n\nPASS in 40 s\nexit 0\n")
        self.assertEqual((c.result, c.passed, c.skipped, c.notes), ("Passed", 1, 1, "skipped: upload"))

    def test_a_changed_test_needs_a_reason(self):
        tests = [summary.Changed("games/new", "added"), summary.Changed("games/mercy", "changed", "`expect`"),
                 summary.Changed("games/old", "removed")]
        lines = summary._changed_lines(tests, "main", {"games/mercy": "the reason was missing"})
        self.assertEqual(lines[4:], ["| games/mercy | changed | `expect` | the reason was missing |",
                                     "| games/old | removed |  | **No reason given** |",
                                     "| games/new | added |  |  |"])

    def test_many_added_tests_are_counted_and_a_changed_one_still_named(self):
        tests = [summary.Changed(f"games/{n}", "added") for n in range(30)] + [summary.Changed("games/old", "changed")]
        lines = summary._changed_lines(tests, "main", {})
        self.assertIn("| games/old | changed |  | **No reason given** |", lines)
        self.assertEqual(lines[-1], "Added 30: 30 in games.")

    def test_the_summary_passes_only_if_every_check_did(self):
        build = {"version": "Project Rio [x] 2.3.3", "commit": "a" * 40, "branch": "x", "sha256": "b" * 64}
        good, bad = self.check("PASS one\nexit 0\n"), self.check("PASS one\n")
        self.assertIn("**Passed.**", summary.markdown([good], build, ["the desktop app"]))
        text = summary.markdown([good, bad], build, [])
        self.assertIn("**Not passed.**", text)
        self.assertIn("Not stated", text)


class Ports(unittest.TestCase):
    """Two emulators given one port: a test could reach the other's game."""

    def start(self, stderr: list[str], **pen):
        """Start a Bullpen whose emulators print these in turn, exiting unless they're ready. Returns the
        ports they were given."""
        ports = []

        def popen(args, stdout, stderr: object, stdin):
            text = said.pop(0)
            stderr.write(text)
            stderr.close()
            stdout.close()
            ports.append(int(args[args.index("--bullpen-port") + 1]))
            return mock.Mock(poll=lambda: None if "READY" in text else 1)

        said = list(stderr)
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(client.subprocess, "Popen", popen), \
                mock.patch.object(client, "_ensure_sys_dir"), \
                mock.patch.object(client.socket, "create_connection") as connect, \
                mock.patch.object(client.Bullpen, "call", return_value={"started": True, "state": "running"}):
            here = Path(__file__)
            started = client.Bullpen(binary=here, iso=here, user_dir=Path(folder), **pen)
            try:
                started.start(timeout=2)
            finally:
                self.connected = [c.args[0][1] for c in connect.call_args_list]
        return ports

    def test_no_port_is_given_twice(self):
        offered = iter([5001, 5001, 5002])
        with mock.patch.object(client.socket, "socket") as s:
            s.return_value.__enter__.return_value.getsockname.side_effect = lambda: ("127.0.0.1", next(offered))
            self.assertEqual([client._free_port(), client._free_port()], [5001, 5002])

    def test_a_taken_port_is_swapped_for_another(self):
        ports = self.start(["Bullpen: can't listen on 127.0.0.1:1\n", "BULLPEN READY\n"])
        self.assertEqual(len(set(ports)), 2)
        self.assertEqual(self.connected, ports[1:])     # never to whoever has the first

    def test_a_port_asked_for_is_not_swapped(self):
        with self.assertRaisesRegex(client.BullpenError, "can't listen"):
            self.start(["Bullpen: can't listen on 127.0.0.1:4000\n"], port=4000)

    def test_any_other_exit_is_not_tried_again(self):
        with self.assertRaisesRegex(client.BullpenError, "no such disc"):
            self.start(["no such disc\n"])


if __name__ == "__main__":
    unittest.main()
