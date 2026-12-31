"""The play lab's parts that need no emulator: python -m unittest discover tests"""

import unittest

from bullpen import games, lab, movie, plays, symbols, trace
from bullpen.client import BullpenError

DTK = symbols.dtk_dir().exists()


class Plays(unittest.TestCase):
    def test_the_library_boots_and_shares_no_name_with_a_kept_game(self):
        kept = {g.name for g in games.load_all()}
        for name, play in plays.LIBRARY.items():
            self.assertNotIn(name, kept)
            self.assertIn("Inning", play.boot())

    def test_edit_changes_one_part_and_leaves_the_original(self):
        play = plays.get("grounder_to_short")
        new = play.edit("situation.outs=2").edit("plan.0.field.throw_to=HOME").edit("plan.0.swing.hit.2=120")
        self.assertEqual((new.situation["outs"], new.plan[0]["field"]["throw_to"], new.plan[0]["swing"]["hit"][2]),
                         (2, "HOME", 120))
        self.assertEqual(play.plan[0]["field"]["throw_to"], "FIRST")
        self.assertNotIn("swing", new.edit("plan.0.swing=").plan[0])
        self.assertEqual(new.edit("situation.runners=1,3").situation["runners"], "1,3")

    def test_a_wrong_edit_says_so(self):
        for change in ("outs=2", "plan.4.do=at_bat", "hud.Outs=1", "plan.0"):
            with self.assertRaises(BullpenError, msg=change):
                plays.get("single_to_center").edit(change)

    def test_vary_plays_every_combination(self):
        got = plays.get("single_to_center").vary(["situation.half=top|bottom", "situation.outs=0|1|2"])
        self.assertEqual(len({(p.situation["half"], p.situation["outs"]) for p in got}), 6)


class Lab(unittest.TestCase):
    def test_moments(self):
        self.assertEqual(lab.moment("fielded+10"), ("fielded", 10))
        self.assertEqual(lab.moment("Outs=1+30"), ("Outs=1", 30))
        self.assertEqual(lab.moment("contact"), ("contact", 0))

    def test_inputs_are_a_movie_controllers_changes(self):
        a, right = movie.pack({"buttons": ["A"]}), movie.pack({"stick": [255, 128]})
        pads = [(movie.NEUTRAL, p) for p in (movie.NEUTRAL, a, a, right, movie.NEUTRAL)]
        self.assertEqual(lab._inputs(pads, 1), [[1, ["A"]], [3, [], [255, 128]], [4, []]])
        self.assertEqual(lab._inputs(pads, 0), [])

    def test_differences(self):
        self.assertEqual(lab.differences({"a": [1, {"b": 2}]}, {"a": [1, {"b": 3}]}), ["a/1/b: 2 > 3"])
        self.assertEqual(lab.differences([1], [1]), [])

    def test_find_wants_every_word(self):
        self.assertTrue(any(line.startswith("pickoff_runner_goes ") for line in lab.find(["pickoff", "runner"])))
        self.assertEqual(lab.find(["pickoff", "nosuchword"]), [])


class Trace(unittest.TestCase):
    def test_an_address_or_a_known_name_needs_no_decomp(self):
        f = trace.field("0x80890B2A:s16=curve")
        self.assertEqual((f.name, f.addr, f.value(b"\xff\xff")), ("curve", 0x80890B2A, -1))
        self.assertEqual(trace.field("HomeScore").type, "u16")
        with self.assertRaises(BullpenError):
            trace.field("0x80890B2A:byte")

    @unittest.skipUnless(DTK, "needs mssb-dtk")
    def test_a_name_from_the_decomp(self):
        self.assertEqual(trace.field("g_Pitcher.anyCurveInput").addr, 0x80890B2A)
        self.assertEqual(trace.field("g_Runners[1].currentBase").addr, 0x8088EF3D + 0x154)
        with self.assertRaisesRegex(BullpenError, "anyCurveInput"):
            trace.field("g_Pitcher.anyCurve")


if __name__ == "__main__":
    unittest.main()
