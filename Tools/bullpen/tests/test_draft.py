"""draft.py and quick_match.py without the game."""

import pytest

from bullpen import quick_match as qm
from bullpen.client import BullpenError
from bullpen.draft import CPU_LEVELS, Settings, Steer, captain_place, captain_screen_pick, start_match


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
    against = [s.cpu_levels for s in settings if s.against_cpu]
    assert {two for one, two in against if one is None} == set(range(len(CPU_LEVELS)))
    assert any(one is not None for one, _ in against)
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
            if team.get("No Captain"):
                assert team["Logo and Chemistry CharID"] not in [p["CharID"] for p in team["Players"]]
    assert captains == set(qm.CAPTAINS)


def test_who_stands_in_for_a_missing_captain():
    mario, luigi, others = 0, 1, [7, 8, 14, 15, 18, 28, 37]
    team = qm.roster([mario, luigi, *others], None, logo_and_chemistry=9)
    assert (captain_place(team["Players"]), captain_screen_pick(team)) == (2, 9)
    team = qm.roster([mario] * 9, None, logo_and_chemistry=9)
    assert captain_place(team["Players"]) == 0
    team = qm.roster([*others, mario, luigi], 8)
    assert (captain_place(team["Players"]), captain_screen_pick(team)) == (8, luigi)
    assert "No Captain" not in team


def test_the_menus_have_one_cpu_level():
    with pytest.raises(BullpenError):
        start_match(None, {}, {}, Settings(player1_cpu_level=1, player2_cpu_level=2))


def cpu_state(away, home, pitcher, batter):
    scaled = [level * 255 // 4 for level in (away, home)]
    return {"levels": [away, home], "scaled": scaled, "multipliers": [round(x / 255, 3) for x in scaled],
            "pitcher": pitcher, "batter": batter}


def test_cpu_levels_are_checked_by_side():
    # Bottom of the inning: the home team bats
    assert qm.check_cpu_levels(cpu_state(3, 0, pitcher=3, batter=0), [3, 0], batting=1) == []
    assert len(qm.check_cpu_levels(cpu_state(3, 0, pitcher=0, batter=3), [3, 0], batting=1)) == 2
    # What a person's team holds means nothing
    assert qm.check_cpu_levels(cpu_state(1, 2, pitcher=1, batter=2), [None, 2], batting=1) == []


def test_a_level_that_is_only_half_set_is_caught():
    """Quick Match set the level after the game had worked out the scaled values from it."""
    state = {**cpu_state(3, 0, pitcher=0, batter=3), "scaled": [127, 127], "multipliers": [0.498, 0.498]}
    assert len(qm.check_cpu_levels(state, [3, 0], batting=0)) == 4
