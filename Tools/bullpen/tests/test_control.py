"""Movies, luck, conditions and the search's own steps, without an emulator."""

import random
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bullpen import mcp_server, msb, observe, rng, search  # noqa: E402
from bullpen.client import BullpenError  # noqa: E402
from bullpen.movie import NEUTRAL, NOBODY, Movie, pack, unpack  # noqa: E402

A = {"buttons": ["A"]}


def a_movie() -> Movie:
    m = Movie(pads=[NOBODY] * 5, hud={"Inning": 3}, boot={"no_replays": True})
    m = m.hold(1, 0, A, 2).hold(2, 1, {"buttons": ["B", "R"], "stick": [255, 0], "l": 40})
    m.events = [{"frame": 3, "addr": 0x80892990, "size": 2, "value": 7, "code": False}, {"frame": 5, "reset": True}]
    m.checks = {2: "0000beef", 5: "12345678"}
    return m


class Movies(unittest.TestCase):
    def test_a_pad_survives(self):
        pad = {"buttons": ["A", "R", "UP"], "stick": [1, 2], "cstick": [3, 4], "l": 5, "r": 6}
        self.assertEqual(unpack(pack(pad)), pad)
        self.assertEqual(pack(None), NEUTRAL)

    def test_text_there_and_back(self):
        self.assertEqual(Movie.loads(a_movie().dumps()), a_movie())

    def test_reads_what_a_person_writes(self):
        m = Movie.loads("bullpen movie 1\n# a note\n\n2\n3 2: a+B 255,128 1: START\n@check 0000beef\n")
        self.assertEqual((len(m), m.pads[0], m.checks), (5, NOBODY, {5: "0000beef"}))
        self.assertEqual(m.pads[4][:2], (pack({"buttons": ["START"]}), pack({"buttons": ["A", "B"], "stick": [255, 128]})))

    def test_says_which_line_is_wrong(self):
        for line in ("3 1: Q", "3 A", "x 1: A", "3 1: A 300,1", "@write 1"):
            with self.assertRaisesRegex(BullpenError, "line 2"):
                Movie.loads(f"bullpen movie 1\n{line}\n")

    def test_edits_move_what_comes_after_and_drop_its_checks(self):
        m = a_movie().insert(2, 10)
        self.assertEqual((len(m), [e["frame"] for e in m.events], m.checks), (15, [13, 15], {2: "0000beef"}))
        self.assertEqual(m.pads[12], a_movie().pads[2])
        self.assertEqual(m.delete(2, 10).pads, a_movie().pads)
        self.assertEqual([e["frame"] for e in a_movie().delete(2, 2).events], [2, 3])

    def test_cut_in_two_and_joined(self):
        m = a_movie()
        rest = m.after(3)
        self.assertEqual((rest.start, rest.checks, len(rest)), (3, {2: "12345678"}, 2))
        self.assertEqual(m.until(3).then(rest), m)


class Luck(unittest.TestCase):
    def test_steps_as_the_game_does(self):
        self.assertEqual(rng.advance(20346, 2276), (((20346 << 3) + 10173 + (20346 & 0x505)) & 0x7FFF,
                                                    ((2276 << 3) + 569 + (2276 & 0x505)) & 0x7FFF))

    def test_before_is_the_step_back(self):
        one = rng.advance(1234, 0)[0]
        self.assertIn(1234, rng.before(one))
        self.assertTrue(all(rng.advance(v, 0)[0] == one for v in rng.before(one)))

    def test_a_draw(self):
        self.assertEqual(rng.draw(500, 0x1FF, 10, 100), ((500 - 255 + 5 + 10) % 100, 260))
        self.assertEqual(rng.draw(0, 255, 0, 100)[0], 253 % 100)      # below zero: C's remainder, sign dropped
        self.assertEqual(rng.draw(7, 9, 1, 1), (0, 7))


def a_look(**writes) -> observe.Look:
    look = observe.Look(bytearray(sum(n for _, n in observe.BLOCKS)), 100)
    for i in range(4):
        look.data[look._at(msb.A.RunnerRosterLoc + i * msb.RUNNER_SIZE, 1)] = 0xFF
    for name, (addr, fmt, value) in writes.items():
        struct.pack_into(fmt, look.data, look._at(addr, struct.calcsize(fmt)), value)
    return look


class Looking(unittest.TestCase):
    def test_phases(self):
        for control, pitcher, phase in ((1, 1, "ready"), (1, 2, "windup"), (1, 3, "pitch"), (2, 5, "live"),
                                        (8, 1, "between"), (9, 0, "over")):
            look = a_look(c=(msb.A.GameControlStateCurr, ">B", control), p=(msb.A.PitcherActionState, ">B", pitcher))
            self.assertEqual(look.phase, phase)

    def test_conditions(self):
        look = a_look(outs=(msb.A.Outs, ">B", 2))
        self.assertTrue(observe.when([{"see": "state.outs", "op": ">=", "value": 2}])(look))
        self.assertFalse(observe.when([{"see": "state.outs", "value": 2}, {"see": "frame", "op": "<", "value": 9}])(look))
        self.assertTrue(observe.when([{"see": "state.outs", "value": 2}, {"see": "frame", "op": "<", "value": 9}], "any")(look))
        self.assertFalse(observe.when([{"see": "runners.0.along", "op": ">", "value": 0}])(look))     # nobody's on

    def test_conditions_only_see(self):
        for path in ("read", "ball.nope", "__class__", "state.__dict__", "state.short"):
            with self.assertRaises(BullpenError):
                observe.when([{"see": path, "value": 1}])(a_look())

    def test_what_isnt_there_has_to_be_read(self):
        with self.assertRaisesRegex(BullpenError, "isn't part of a Look"):
            a_look().read(0x80000000)

    def test_every_feature_has_a_name(self):
        self.assertEqual(len(a_look().features()), len(observe.FEATURES))


class Searching(unittest.TestCase):
    def test_changes_keep_the_length_and_the_moves(self):
        moves = [pack(m) for m in (None, A)]
        changes = search._Changes(random.Random(3), {0: moves, 1: moves}, 100)
        a, b = changes.fresh(), changes.fresh()
        for _ in range(500):
            a, b = b, changes.change(a, b)
            for line in b.values():
                self.assertEqual(sum(n for n, _ in line), 100)
                self.assertTrue({pad for _, pad in line} <= set(moves))

    def test_soonest_is_best_and_near_beats_nothing(self):
        def looks(outs_at):
            out = []
            for f in range(5):
                look = a_look(o=(msb.A.NumOutsDuringPlay, ">B", outs_at is not None and f >= outs_at))
                look.frame = f
                out.append(look)
            return out
        goal = search.reach(lambda now: now.state.outs_during_play > 0, closer=lambda now: now.frame)
        self.assertGreater(goal(looks(1)), goal(looks(3)))
        self.assertGreater(goal(looks(4)), goal(looks(None)))
        self.assertEqual(goal(looks(None)), (0, 4))


class AgentTools(unittest.TestCase):
    def test_every_tool_in_the_file_is_offered(self):
        import asyncio
        import re
        offered = {t.name for t in asyncio.run(mcp_server.server.list_tools())}
        text = Path(mcp_server.__file__).read_text(encoding="utf-8")
        self.assertEqual(offered, set(re.findall(r"@_tool\(\)\ndef (\w+)", text)))
        # Run as a program, the server starts at the end of the file: anything after that is never offered
        self.assertTrue(text.rstrip().endswith('if __name__ == "__main__":\n    main()'))


if __name__ == "__main__":
    unittest.main()
