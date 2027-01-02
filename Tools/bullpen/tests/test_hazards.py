"""Tests of the hazard planner against values recorded from the running game. No emulator needed.

    Tools/bullpen/.venv/bin/python -m unittest discover Tools/bullpen/tests
"""

from __future__ import annotations

import unittest

from pyrio import Character

from bullpen import hazards
from bullpen.hazards import Luck, Plan

TOADETTE = Plan("plant-0", "Yoshi Park", "Toadette", "Mario",
                {"kind": "charge", "star": False, "contact_frame": 8, "direction": "pull", "stick": "up",
                 "box_x": 0.45},
                (6525, 10168, 237), (2105, 24933, 278), 11584, 1229, 431, 121, (0, 0, 0), "SOUR_LEFT", 149,
                0.13, ())
MAGIKOOPA = Plan("cannon-1", "DK Jungle", "Magikoopa(R)", "Mario",
                 {"kind": "charge", "star": False, "contact_frame": 5, "direction": "none", "stick": "none",
                  "box_x": -0.05},
                 (4855, 23216, 237), (9796, 21623, 278), 30326, 1128, 371, 156, (0, 0, 0), "NICE_LEFT", 164,
                 0.85, ())


class Flying(unittest.TestCase):
    def test_exact_to_the_last_bit(self):
        ball = (-0.14995908737182617, 1.41605806350708, 0.8521977066993713)
        speed = (-0.14720165729522705, 0.3660581409931183, 0.45219770073890686)
        push = (-9.129933459917083e-05, -0.0011999999405816197, -8.908779273042455e-05)
        for _ in range(59):
            ball, speed = hazards.step(ball, speed, push)
        self.assertEqual(ball, (-8.01865291595459, 14.149022102355957, 24.418241500854492))
        self.assertEqual(speed, (-0.1210087239742279, 0.0815872922539711, 0.3522779941558838))


class HazardLuck(unittest.TestCase):
    def test_back_undoes_draws(self):
        luck = Luck(8365)
        for _ in range(6):
            luck.below(3)
        self.assertEqual(luck.back(6).state, 8365)

    def test_thwomps_drew_before_contact(self):
        # Contact luck and the six fall speeds, read from the running game
        luck = Luck(8365).back(6)
        self.assertEqual([(1, 3, 5)[luck.below(3)] for _ in range(6)], [5, 1, 3, 3, 5, 3])


class Played(unittest.TestCase):
    """Hits the game made, worked out again from their plans."""

    def test_plant(self):
        hit = hazards.simulate_again(TOADETTE)
        self.assertEqual((hit.horizontal_angle, hit.power, hit.inputs.rng), (1229, 121, TOADETTE.contact_rng))
        flown = hazards.fly(hit, TOADETTE.stadium_luck)
        self.assertEqual(flown.meets(hazards.targets()["plant-0"]), 149)

    def test_barrel(self):
        flown = hazards.fly(hazards.simulate_again(MAGIKOOPA), MAGIKOOPA.stadium_luck)
        self.assertEqual((flown.barrel.cannon, flown.barrel.fired), ("cannon-1", 82))
        self.assertEqual(flown.meets(hazards.targets()["cannon-1"]), 164)


class Planning(unittest.TestCase):
    def test_every_hazard_is_a_target(self):
        kinds = [t.kind for t in hazards.targets().values()]
        self.assertEqual({k: kinds.count(k) for k in kinds},
                         {"tornado": 2, "piranha": 6, "block": 16, "cannon": 2})

    def test_plans_reach_their_target(self):
        for target, batter in (("tornado-1", "Petey"), ("plant-2", "Koopa(R)"), ("note-0", "Bro(F)")):
            made = hazards.first_plan(target, Character.parse(batter))
            self.assertIsNotNone(made, target)
            flown = hazards.fly(hazards.simulate_again(made), made.stadium_luck)
            self.assertEqual(flown.meets(hazards.targets()[target]), made.arrives)


if __name__ == "__main__":
    unittest.main()
