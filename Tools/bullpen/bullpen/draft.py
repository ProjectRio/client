"""Drafts a match on the game's own screens, from two rosters, as two players would.

    with Bullpen(...) as pen:
        menus.wait_for_main_menu(pen)
        draft.start_match(pen, player1, player2, draft.Settings(stadium=3, innings=5))

The rosters are the client's saved ones (MSB_Roster.h): nine players in batting order with a CharID,
Fielding Position, Batting Hand, Fielding Hand, Superstar and Captain. Everything is picked with the
controllers: captains, characters (in the order Quick Match gives them, captain first), colours, batting
order, hands, superstars, positions, stadium and game settings. The one thing written to memory is the
unlocks, which a fresh memory card doesn't have and superstars and Bowser's Castle need.

The menus' own rules hold: a character can be picked once, and only one colour of it, so a match with
duplicates can't be drafted. Nor can a logo be chosen: the game picks it.

A roster with "No Captain" is drafted as with the No Captain Required Gecko code: its "Logo and Chemistry
CharID" is picked on the captain screen, but the draft starts empty and nine others are picked.

Each screen is steered by the game's own cursor. Steer learns where each press goes, so there's no table
of any screen's layout here.

Addresses and screens are from mssb-dtk: captain_select.c, character_select.c, team_management.c,
stadium_select.c and game_settings_input.c.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Callable

from . import menus, msb, symbols
from .client import Bullpen, BullpenError

TABLES = 0x8034E9A0                    # Static_Stats_Tables
CAPTAINS = TABLES + 0x46E0             # captainSelectedID, s32[2]
PORT_OF_TEAM = TABLES + 0x46F8         # playerNumberByPort, s8[4]
CAPTAIN_PLACE = TABLES + 0x4709         # capLocationInOrder, s8[2]
STARRED = TABLES + 0x489B              # charIsStarred, u8[2][9]
ROSTER = 0x80353BE0                    # inMemRoster[2][9]
ROSTER_SIZE = 0xA0
CHAR_ID, FIELDING_HAND, BATTING_HAND = 0x24, 0x26, 0x27
LINEUP = 0x80354720                    # lineUpInfoStruct[2][9]: slot, batting order, position, in the lineup
UNLOCKS, UNLOCK_COUNT = 0x80361B20, 0xF8   # superstarUnlocked, and what else can be unlocked after it
CAPTAIN_BY_CURSOR = 0x800FE5D4         # mapCaptainCursorPositionToCharID, u8[12]
SCREEN_PTR = 0x803CBBCC                # menuControlVariables; currentScreen is the u16 at +2
MAIN_MENU, CAPTAIN_SELECT, DRAFT, LINEUPS, STADIUM, SETTINGS = 5, 9, 10, 11, 12, 13
BUSY = 0x803C66B0 + 0x5D               # gameSetUpStep.currentCharacterSelectProcess, u8[2]
DRAFTED = 0x803C6724 + 2               # cursorPositions.roster.rosterCharID, s8[2][9]
DRAFTED_POSITION = 0x803C6724 + 0x14   # positionSwapMapping, s8[2][9]
TEAM_MENU = 0x803297E0                 # g_TeamManagement
SWAPPING, EDITING, LINEUP_CURSOR, CONFIRMED, VIEW = (TEAM_MENU + x for x in (0xCF3C, 0xCF43, 0xCF46, 0xCF4E, 0xCF52))
GAME_SETTINGS = 0x803C5F04
SETTING_VALUES, SETTING_CURSOR = GAME_SETTINGS + 0x3B, GAME_SETTINGS + 0x65
BATS_FIRST, STAR_SKILLS, INNINGS, MERCY = 1, 2, 3, 4
MATCH_CODE, CPU_VS_CPU = 0x800E86FC + 0x10, 2      # g_d_GameSettings.p2_CPU_match_code
CAPTAIN_IDS = (0, 1, 2, 3, 4, 5, 6, 9, 10, 11, 17, 19)
CPU_LEVELS = ("Special", "Strong", "Normal", "Weak")    # the game's values, 0 to 3

# The menus REL's, from its .bss
CURSORS = 0xF410                       # menuCursors: captain s32[4] +0x10, grid s32[2] +0x20, stadium +0x44, CPU level +0x4C
CSS = 0xF468                           # cssWork: lineup cursor s32[2] +0, CPU level menu's step +0x33, on the grid u8[2] +0x41
CAPTAIN_STATE = 0x100B8                # capSelectState: captain locked u8[2] +0x10, team confirmed u8[2] +0x2E
DONE = 9
GRID_CURSOR = 0x803C6028 + 0x18        # charSelectStruct.cursorPos, s16[4] by controller
GRID_CHARACTERS = 0x800FDE84           # characterIconsOnCSS, u8[36]: three rows of twelve

# What No Captains.c (ProjectRio-Modding) changes in the menus REL that a draft without mistakes meets
EMPTY_DRAFT = (0x806527E0, 0x80050000, 0x3800FFFF)          # the draft starts with nobody, not the captain
CPU_HAS_NO_CAPTAIN = (0x806BBAAC, 0x5768063E, 0x3900FFFF)   # don't look for the CPU's captain

# The characters the grid shows once, whose other colours are picked with L (variantPairs)
VARIANTS: list[list[int]] = []


@dataclass(frozen=True)
class Settings:
    """What the Quick Match window asks for (MSBNewMatch::Settings)."""
    stadium: int = 0            # the stadium select screen's order: Mario Peach Wario Yoshi DK Bowser
    innings: int = 9
    star_skills: bool = True
    mercy: bool = True
    player1_is_home: bool = False
    player1_cpu_level: int | None = None    # set if the CPU plays that team: see CPU_LEVELS. It can play both,
    player2_cpu_level: int | None = None    # but not only player 1's
    player2_port: int = 2       # counts from 1

    @property
    def against_cpu(self) -> bool:
        """The CPU plays player 2's team, whoever plays player 1's."""
        return self.player2_cpu_level is not None

    @property
    def cpu_levels(self) -> tuple[int | None, int | None]:
        return self.player1_cpu_level, self.player2_cpu_level


def captain_place(players: list[dict]) -> int:
    """Whose place in the batting order the game treats as the captain's. On a team with no captain it's the
    first player without captain star moves, so that nobody gets those for 1 star instead of 2."""
    places = [i for i, p in enumerate(players) if p["Captain"]] or \
        [i for i, p in enumerate(players) if p["CharID"] not in CAPTAIN_IDS]
    return places[0] if places else 0


def captain_screen_pick(roster: dict) -> int:
    """The character that gives the team its logo and chemistry: the captain, if it has one."""
    if roster.get("No Captain"):
        return roster["Logo and Chemistry CharID"]
    return next(p["CharID"] for p in roster["Players"] if p["Captain"])


class Steer:
    """Moves a cursor to where it's wanted, learning where each press takes it."""

    def __init__(self, draft: "Draft", port: int, read: Callable[[], int], buttons=("RIGHT", "DOWN", "LEFT", "UP")):
        self.draft, self.port, self.read, self.buttons = draft, port, read, buttons
        self.moves: dict[int, dict[str, int]] = {}

    def _next(self, here: int, want: int) -> str:
        """The first press of the shortest known way there, or else to the nearest press not tried yet."""
        untried, seen, queue = None, {here}, deque([(here, "")])
        while queue:
            at, first = queue.popleft()
            for button in self.buttons:
                to = self.moves.get(at, {}).get(button)
                if to is None:
                    untried = untried or first or button
                elif to == want:
                    return first or button
                elif to not in seen:
                    seen.add(to)
                    queue.append((to, first or button))
        if untried is None:
            raise BullpenError(f"no press reaches {want} from {here}: {self.moves}")
        return untried

    def to(self, want: int, presses: int = 150) -> None:
        for _ in range(presses):
            here = self.read()
            if here == want:
                return
            button = self._next(here, want)
            self.draft.press(self.port, button)
            if self.read() == here and button not in self.moves.get(here, {}):
                # Nothing there, or the screen wasn't listening: captain select isn't while a model loads
                self.draft.wait(40)
                self.draft.press(self.port, button)
            self.moves.setdefault(here, {})[button] = self.read()
        raise BullpenError(f"the cursor never reached {want}; it's at {self.read()}")


class Draft:
    def __init__(self, pen: Bullpen, player1: dict, player2: dict, settings: Settings = Settings()):
        self.pen, self.settings = pen, settings
        self.teams = (player1["Players"], player2["Players"])
        self.captains = (captain_screen_pick(player1), captain_screen_pick(player2))
        self.no_captain = (bool(player1.get("No Captain")), bool(player2.get("No Captain")))
        self.bss = symbols.rel_sections(pen)["menus"][".bss"]
        if not VARIANTS:
            ids = pen.read(0x80108EDC, 2, type="s16", count=45)
            VARIANTS.extend([c for c in ids[i:i + 5] if c >= 0] for i in range(0, 45, 5))

    # ---- pressing and looking ----

    def ports(self) -> tuple[int, int]:
        """The controller that picks each team."""
        return 0, 0 if self.settings.against_cpu else self.settings.player2_port - 1

    def screen(self) -> int:
        return self.pen.read(self.pen.read(SCREEN_PTR, 4) + 2, 2)

    def settle(self, frames: int = 4) -> None:
        """Until the screen's animations are over: it takes no input before then."""
        self.pen.run(frames=frames)
        self.pen.run(until=[msb.cond(BUSY, 0, size=2)], frames=240)
        self.pen.run(frames=2)

    def wait(self, frames: int) -> None:
        self.pen.run(frames=frames)

    def press(self, port: int, button: str) -> None:
        self.settle(1)
        self.pen.press(port, [button], frames=2)
        self.settle(5 + self.pen.input_delay)      # netplay's presses reach the game late

    def press_until(self, port: int, button: str, done: Callable[[], bool], what: str, tries: int = 25) -> None:
        for _ in range(tries):
            if done():
                return
            self.press(port, button)
        if not done():
            raise BullpenError(f"{button} on controller {port + 1} never got {what} (screen {self.screen()})")

    def wait_for_screen(self, screen: int, port: int | None = None, frames: int = 1800) -> None:
        for _ in range(frames // 10):
            if self.screen() == screen:
                break
            self.pen.run(frames=10)
        else:
            raise BullpenError(f"screen {screen} never opened: still on {self.screen()}")
        self.pen.run(frames=60)
        self.settle()

    def _s32(self, offset: int) -> int:
        return self.pen.read(self.bss + offset, 4, type="s32")

    def _u8(self, offset: int) -> int:
        return self.pen.read(self.bss + offset)

    # ---- the screens, in order ----

    def run(self) -> None:
        pen = self.pen
        self._unlock()
        for _ in range(10):
            menus.main_menu(pen, "exhibition")
            pen.run(frames=30)
            if self.screen() != MAIN_MENU:
                break
        self.wait_for_screen(CAPTAIN_SELECT)
        if any(self.no_captain):
            self._patch(*EMPTY_DRAFT)
            if self.no_captain[1]:
                self._patch(*CPU_HAS_NO_CAPTAIN)
        self.pick_captains()
        self.wait_for_screen(DRAFT)
        for team in (0, 1):
            self.pick_team(team)
        if self.settings.against_cpu:
            self.pick_cpu_level()
        self.wait_for_screen(LINEUPS)
        for team in (0, 1):
            self.set_lineup(team)
        self.wait_for_screen(STADIUM)
        Steer(self, 0, lambda: self._s32(CURSORS + 0x44), ("RIGHT", "LEFT")).to(self.settings.stadium)
        self.press_until(0, "A", lambda: self.screen() == SETTINGS, "to the game settings", tries=80)
        self.wait_for_screen(SETTINGS)
        self.set_settings()

    def _unlock(self) -> None:
        for addr in range(UNLOCKS, UNLOCKS + UNLOCK_COUNT, 4):
            self.pen.write(addr, 0x01010101, 4)

    def _patch(self, addr: int, original: int, new: int) -> None:
        if self.pen.read(addr, 4) != original:
            raise BullpenError(f"{addr:#x} isn't the instruction No Captains.c replaces")
        self.pen.write_code(addr, new)

    def pick_captains(self) -> None:
        ports = self.ports()
        if not self.settings.against_cpu:
            joined = menus.PORTS_IN_MATCH + ports[1]
            self.press_until(ports[1], "A", lambda: self.pen.read(joined) == 0, "into the match")
        for team, port in enumerate(ports):
            captain = self.captains[team]
            cursor = list(self.pen.read_bytes(CAPTAIN_BY_CURSOR, 12)).index(captain)
            slot_cursor = Steer(self, port, lambda: self._s32(CURSORS + 0x10 + 4 * team))
            def locked() -> bool:
                return self.screen() != CAPTAIN_SELECT or bool(self._u8(CAPTAIN_STATE + 0x10 + team))
            slot_cursor.to(cursor)
            self.pen.run(frames=40)     # the captain's model loads, and A waits for it
            self.press_until(port, "A", locked, f"team {team + 1}'s captain")
            got = self.pen.read(CAPTAINS + 4 * team, 4)
            if got != captain:
                raise BullpenError(f"team {team + 1}'s captain is {got}, not {captain}")

    def pick_team(self, team: int) -> None:
        port, players = self.ports()[team], self.teams[team]
        order = sorted(players, key=lambda p: not p["Captain"])     # stable, as MSBNewMatch's
        base = {c: group[0] for group in VARIANTS for c in group}
        drafted = lambda: list(self.pen.read(DRAFTED + 9 * team, 1, type="s8", count=9))
        positions = list(self.pen.read(DRAFTED_POSITION + 9 * team, 1, type="s8", count=9))
        cursor = Steer(self, port, lambda: self._s32(CSS + 4 * team))
        # Which cell of the grid, since a taken one has no character. The CPU's team has the other cursor
        marker = 1 if self.settings.against_cpu and team == 1 else port
        grid = Steer(self, port, lambda: self.pen.read(GRID_CURSOR + 2 * marker, 2))
        cells = list(self.pen.read_bytes(GRID_CHARACTERS, 36))
        on_grid = lambda: bool(self._u8(CSS + 0x41 + team))
        first = 0 if any(self.no_captain) else 1        # the game drafts the captain itself
        for slot, player in enumerate(order[first:], first):
            want = base.get(player["CharID"], player["CharID"])
            if on_grid() and self._s32(CSS + 4 * team) != positions[slot]:
                self.press_until(port, "B", lambda: not on_grid(), "off the grid")
            if not on_grid():
                cursor.to(positions[slot])
                self.press_until(port, "A", on_grid, "onto the grid")
            grid.moves.clear()      # the cursor skips whoever was just picked
            grid.to(cells.index(want))
            self.press_until(port, "A", lambda: drafted()[slot] == want, f"character {want}")
        for slot, player in enumerate(order):
            if drafted()[slot] != player["CharID"]:
                cursor.to(positions[slot])
                self.press_until(port, "L", lambda: drafted()[slot] == player["CharID"], f"colour {player['CharID']}")
        cursor.to(DONE)
        confirmed = lambda: self.screen() != DRAFT or bool(self._u8(CAPTAIN_STATE + 0x2E + team))
        if self.settings.against_cpu and team == 1:
            self.press(port, "A")
            return
        self.press_until(port, "A", confirmed, f"team {team + 1} confirmed")

    def pick_cpu_level(self) -> None:
        for _ in range(60):
            if self._u8(CSS + 0x33) == 1 and self._u8(CSS + 0x34):
                break
            self.pen.run(frames=10)
        else:
            raise BullpenError("the CPU level menu never opened")
        self.settle()
        # Top to bottom: Weak, Normal, Strong, Special
        Steer(self, 0, lambda: self._s32(CURSORS + 0x4C), ("DOWN", "UP")).to(3 - self.settings.player2_cpu_level)
        self.press_until(0, "A", lambda: self.screen() == LINEUPS, "past the CPU's level", tries=80)

    def _player(self, team: int, slot: int) -> tuple[int, int, int]:
        raw = self.pen.read_bytes(ROSTER + ROSTER_SIZE * (9 * team + slot), 0x28)
        return raw[CHAR_ID + 1], raw[BATTING_HAND], raw[FIELDING_HAND]

    def _position(self, team: int, slot: int) -> int:
        return self.pen.read(LINEUP + 4 * (9 * team + slot) + 2)

    def set_lineup(self, team: int) -> None:
        port, players, pen = self.ports()[team], self.teams[team], self.pen
        row = lambda: pen.read(LINEUP_CURSOR + team, type="s8")
        swapping = lambda: bool(pen.read(SWAPPING + team))
        if self.settings.against_cpu and team == 1 and not pen.read(EDITING):
            raise BullpenError("player 1 isn't editing the CPU's lineup")

        def swap(cursor: Steer, a: int, b: int) -> None:
            cursor.to(a)
            self.press_until(port, "A", swapping, "a player picked up")
            Steer(self, port, cursor.read, cursor.buttons).to(b)    # the cursor wraps differently now
            self.press_until(port, "A", lambda: not swapping(), "a player put down")

        order = Steer(self, port, row, ("DOWN", "UP"))
        for slot, player in enumerate(players):
            here = next(i for i in range(9) if self._player(team, i)[0] == player["CharID"])
            if here != slot:
                swap(order, slot + 1, here + 1)
        for slot, player in enumerate(players):
            hands = (player["Batting Hand"], player["Fielding Hand"])
            starred = STARRED + 9 * team + slot
            if self._player(team, slot)[1:] != hands:
                order.to(slot + 1)
                self.press_until(port, "X", lambda: self._player(team, slot)[1:] == hands, f"hands {hands}")
            if bool(pen.read(starred)) != bool(player["Superstar"]):
                order.to(slot + 1)
                self.press(port, "Y")
                for _ in range(20):
                    if bool(pen.read(starred)) == bool(player["Superstar"]):
                        break
                    pen.run(frames=10)
                else:
                    raise BullpenError(f"Y never changed whether character {player['CharID']} is a superstar")
        if any(self._position(team, i) != p["Fielding Position"] for i, p in enumerate(players)):
            self.press_until(port, "R", lambda: pen.read(VIEW + team) == 1, "the defence")
            field = Steer(self, port, lambda: self._position(team, row() - 1) if row() else -1)
            for slot, player in enumerate(players):
                if self._position(team, slot) != player["Fielding Position"]:
                    swap(field, self._position(team, slot), player["Fielding Position"])
            self.press_until(port, "L", lambda: pen.read(VIEW + team) == 0, "the batting order")
        order.to(0)
        self.press_until(port, "A", lambda: self.screen() != LINEUPS or bool(pen.read(CONFIRMED + team)),
                         f"team {team + 1}'s lineup confirmed")

    def set_settings(self) -> None:
        s = self.settings
        row = Steer(self, 0, lambda: self.pen.read(SETTING_CURSOR, type="s8"), ("DOWN", "UP"))
        for setting, value in ((BATS_FIRST, int(s.player1_is_home)), (STAR_SKILLS, int(s.star_skills)),
                               (INNINGS, s.innings // 2), (MERCY, int(s.mercy))):
            row.to(setting)
            self.press_until(0, "RIGHT", lambda: self.pen.read(SETTING_VALUES + setting) == value,
                             f"setting {setting} to {value}")
        row.to(0)
        if s.player1_cpu_level is not None:
            self.pen.write(MATCH_CODE, CPU_VS_CPU)
        for team in (0, 1):
            if self.no_captain[team]:
                self.pen.write(CAPTAIN_PLACE + team, captain_place(self.teams[team]))
        self.pen.press(0, ["A"], frames=2)


def start_match(pen: Bullpen, player1: dict, player2: dict, settings: Settings = Settings()) -> msb.GameState:
    """From the main menu to the first pitch of the match.

    The menus have no CPU vs. CPU, so for one it's drafted as a match against the CPU, then switched to the
    game's own CPU vs. CPU before it loads. Both teams get the one level the menus have."""
    if settings.player1_cpu_level is not None and settings.player1_cpu_level != settings.player2_cpu_level:
        raise BullpenError("the menus have one CPU level, so both teams' has to be the same")
    Draft(pen, player1, player2, settings).run()
    msb.wait_for_game_start(pen, 9000)
    msb.wait_for_pitch_ready(pen)
    return msb.read_state(pen)
