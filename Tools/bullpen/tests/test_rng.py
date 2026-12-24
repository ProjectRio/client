"""Tests of the random number model and the hit finder, against pyrio and the values recorded from
the running game. No emulator needed.

    Tools/bullpen/.venv/bin/python -m unittest discover Tools/bullpen/tests
"""

from __future__ import annotations

import random
import unittest
from dataclasses import replace

from pyrio import Character, ChargeType, Hand, PitchType, SwingType
from pyrio.sim import HitInputs, simulate_hit

from bullpen import batting, hits, rng, tas
from bullpen.hits import Goal
from bullpen.rng import Rng


def at_bat(batter=Character.MARIO, **more) -> HitInputs:
    given = dict(batter=batter, pitcher=Character.BOWSER, pitch_type=PitchType.CURVE,
                 swing=SwingType.SLAP, batting_hand=Hand.RIGHT, batter_x=0.0, ball_x=0.0,
                 charge_power_up=1.0, charge_power_down=1.0)
    given.update(more)
    return HitInputs(**given)


class Steps(unittest.TestCase):
    def test_matches_the_running_game(self):
        # (release, frames, contact) read from the running game
        for start, n, end in (((32382, 12472, 300), 33, (19069, 12472, 333)),
                              ((28218, 17952, 256), 44, (9282, 2946, 300)),
                              ((32734, 4901, 220), 44, (10810, 17197, 264)),
                              ((12557, 4590, 222), 44, (11471, 12472, 266))):
            self.assertEqual(Rng(*start).step(n).values, end)

    def test_values_die_out(self):
        self.assertEqual(len(rng.settled(1, 0)), rng.SEEDS)
        sizes = [len(rng.settled(1, n)) for n in (0, 30, 60, 120, 1000)]
        self.assertEqual(sizes, sorted(sizes, reverse=True))
        self.assertEqual(sizes[-1], 542)     # only the cycles: 448 + 43 + 39 + 10 + 1 + 1
        state = Rng(1234, 4321, 0).step(120)
        self.assertIn(state.s1, rng.settled(1, 120))
        self.assertIn(state.s2, rng.settled(2, 120))

    def test_cycle(self):
        tail, loop = rng.cycle(1, 43)
        self.assertEqual((tail, len(loop)), (0, 448))


class Recipes(unittest.TestCase):
    def test_agrees_with_pyrio(self):
        r = random.Random(1)
        pool = list(Character)
        tried = 0
        while tried < 6000:
            who = r.choice(pool)
            pitch = r.choice(list(PitchType))
            ab = at_bat(who, pitcher=r.choice(pool), pitch_type=pitch,
                        charge_type=r.choice((ChargeType.SLIDER, ChargeType.PERFECT))
                        if pitch is PitchType.CHARGE else None,
                        batting_hand=r.choice(list(Hand)), stars=r.randint(0, 4),
                        is_captain=r.random() < 0.5, is_easy_batting=r.random() < 0.3,
                        chemistry_links_on_base=r.randint(0, 3))
            options = list(hits.choices(ab, kinds=(r.choice(("slap", "charge", "star")),)))
            for choice in r.sample(options, min(6, len(options))):
                state = Rng(r.randrange(-300, 33000), r.randrange(rng.SEEDS), r.randrange(900))
                inputs = hits.inputs_for(ab, choice, state)
                made, contact = hits.recipe(inputs)
                got = simulate_hit(inputs)
                self.assertEqual((made.angles(state), contact),
                                 ((got.horizontal_angle, got.vertical_angle), got.contact_type.id),
                                 (who, choice, state))
                tried += 1


class Finding(unittest.TestCase):
    def test_solution_gives_the_hit(self):
        goal = Goal.near(horizontal=20, vertical=25, angle=1)
        found = hits.solve(at_bat(), goal, at_play=260)
        self.assertTrue(found and found[0].reachable)
        for s in found[:20]:
            if s.reachable:
                self.assertTrue(goal.matches(simulate_hit(
                    hits.inputs_for(at_bat(), s.choice, s.example))))
                self.assertIn(s.example.s1, s.s1)

    def test_shares_match_counting(self):
        goal, r = Goal.near(horizontal=10, vertical=15, angle=4), random.Random(2)
        s = hits.solve(at_bat(), goal, at_play=200, settled=0, frames=(6,))[0]
        made, _ = hits.recipe(hits.inputs_for(at_bat(), s.choice))
        n = 60000
        ok = sum(goal.angles_ok(*made.angles(Rng(r.randrange(32768), r.randrange(32768), 200)))
                 for _ in range(n))
        self.assertAlmostEqual(ok / n, s.share, delta=0.01)
        self.assertAlmostEqual(s.share, s.reachable_share, delta=1e-9)

    def test_recorded_hit_is_found(self):
        state = Rng(9282, 2946, 300)
        hit = hits.menu(at_bat(), state, limit=40)[7]
        goal = Goal.raw(hit.result.horizontal_angle, hit.result.vertical_angle, hit.result.power)
        self.assertTrue(any(state.s1 in s.s1 for s in hits.solve(at_bat(), goal, at_play=300)))
        self.assertTrue(hits.menu(at_bat(), state, goal))

    def test_impossible_hit(self):
        # No swing reaches 200 power for Mario off Bowser's curve
        self.assertEqual(hits.solve(at_bat(), Goal(power=(400, 500))), [])

    def test_waits(self):
        start, goal = Rng(11111, 2222, 170), Goal.near(horizontal=0, vertical=20, angle=1)
        for wait, hit in hits.find_waits(at_bat(), start, goal, waits=range(200), frames=(5, 6)):
            self.assertTrue(goal.matches(simulate_hit(
                hits.inputs_for(at_bat(), hit.choice, start.step(wait)))))

    def test_goal_needs_known_fields(self):
        with self.assertRaises(ValueError):
            Goal.parse({"angle": 3})
        self.assertEqual(Goal.parse({"power": [100, 120]}).power, (100, 120))


class Live(unittest.TestCase):
    """The parts of batting.py and tas.py that work without a game."""

    def test_aim_and_offset_undo_each_other(self):
        for who in (Character.MARIO, Character.DAISY):
            for aim in (0, 40, 100, 130, 200):
                self.assertAlmostEqual(hits.aim_at(who, hits.offset(who, aim)), aim)

    def test_charge_by_contact_frame(self):
        # Three swings recorded in the running game: full at 30 frames, falling from 60, 0 at 180
        for crosses, frame, down in ((123, 3, 0.5), (94, 6, 0.7667), (94, 9, 0.7917)):
            up, got = batting.charges_by_frame(crosses, 30, 60)[frame]
            self.assertEqual(up, 1.0)
            self.assertAlmostEqual(got, down, places=4)

    def test_only_curves_bend(self):
        tried = tas.pitches(waits=(0, 3))
        self.assertTrue(all(p["pitch"] == "curve" for p in tried if "curve" in p))
        self.assertEqual(tried[0], {"do": "take", "pitch": "curve"})


if __name__ == "__main__":
    unittest.main()
