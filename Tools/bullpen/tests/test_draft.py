"""draft.py and quick_match.py without the game."""

import pytest

from bullpen import quick_match as qm
from bullpen.client import BullpenError
from bullpen.draft import Steer


class Grid:
    """A 4 by 3 grid that wraps, whose cursor jumps over the taken cells."""

    def __init__(self, taken=()):
        self.at, self.taken, self.presses, self.asleep = 0, taken, 0, 0

    def wait(self, frames):
        self.asleep = 0

    def press(self, port, button):
        self.presses += 1
        if self.asleep:
            return
        x, y = self.at % 4, self.at // 4
        dx, dy = {"RIGHT": (1, 0), "LEFT": (-1, 0), "DOWN": (0, 1), "UP": (0, -1)}[button]
        for _ in range(4):
            x, y = (x + dx) % 4, (y + dy) % 3
            if y * 4 + x not in self.taken:
                self.at = y * 4 + x
                return


@pytest.mark.parametrize("want", range(1, 12))
def test_steer_finds_every_cell_and_remembers(want):
    grid = Grid()
    steer = Steer(grid, 0, lambda: grid.at)
    steer.to(want)
    assert grid.at == want
    steer.to(0)
    grid.presses = 0
    steer.to(want)
    assert grid.at == want and grid.presses <= 12


def test_steer_does_not_take_a_missed_press_for_a_wall():
    grid = Grid()
    grid.asleep = 1
    Steer(grid, 0, lambda: grid.at).to(1)
    assert grid.at == 1


def test_steer_says_when_it_cannot_get_there():
    grid = Grid(taken=(5,))
    with pytest.raises(BullpenError):
        Steer(grid, 0, lambda: grid.at).to(5)


def test_the_cases_cover_every_option():
    settings = qm.SETTINGS.values()
    assert {s.stadium for s in settings} == set(range(6))
    assert {s.innings for s in settings} == {1, 3, 5, 7, 9}
    assert {s.player2_port for s in settings if not s.against_cpu} == {2, 3, 4}
    for switch in ("star_skills", "mercy", "player1_is_home", "against_cpu"):
        assert {getattr(s, switch) for s in settings} == {True, False}


def test_the_drafted_teams_can_be_drafted():
    colour = {c: g for g in qm.COLOURS for c in g}
    captains = set()
    for one, two, _ in qm.cases().values():
        players = one["Players"] + two["Players"]
        assert len({colour.get(p["CharID"], p["CharID"]) for p in players}) == 18
        for team in (one, two):
            assert sorted(p["Fielding Position"] for p in team["Players"]) == list(range(9))
            captains |= {p["CharID"] for p in team["Players"] if p["Captain"]}
    assert captains == set(qm.CAPTAINS)
