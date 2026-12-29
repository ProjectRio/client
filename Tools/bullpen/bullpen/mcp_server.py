"""Bullpen MCP server: lets an agent drive a headless Project Rio client.

The server holds one emulator between calls, so an agent can boot a scenario, step it, read and
write memory, press buttons, take screenshots and read the stat files the client writes.

    .venv/bin/python -m bullpen.mcp_server        (stdio)
"""

from __future__ import annotations

import base64
import functools
import os
import tempfile
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.utilities.types import Image

from . import hud as hudmod
from . import (batting, env, fielding, fork, hits, menus, movie, msb, observe, play, players, rng, search,
               statfile, symbols, tas)
from .client import Bullpen, BullpenError

INSTRUCTIONS = """\
Bullpen runs the Project Rio client (Mario Superstar Baseball on Dolphin) headless and lets you
control it. One emulator at a time; it stays running between calls and is paused whenever no
call is running it.

Typical use:
1. bullpen_make_hud to write a game situation (inning, outs, count, runners) as a HUD file, then
   bullpen_start with it: the game boots straight into that at bat. Keep the human ("Bullpen") as the
   away team against a CPU home team; the human is controller port 0.
2. bullpen_play_step to play one pitch as the batter (take, swing with a frame delay, steal), or drive
   inputs yourself with bullpen_press / bullpen_pad_script and bullpen_run. bullpen_swing swings so
   the bat meets the ball on the swing frame you pick (2-10 slap, 3-9 charge; early frames pull,
   late ones go the other way), optionally walking the box to aim for a contact quality.
   bullpen_throw pitches for a human pitcher (curve, change-up, slider, perfect, star), and
   bullpen_bunt bunts or fakes one. A swing with star=true is a star swing.
   bullpen_trace_play then steps the live ball frame by frame, recording the ball, all nine fielders
   and every throw; bullpen_fielders and bullpen_ball read them at any moment.
3. bullpen_state for the game's situation, bullpen_read / bullpen_write for any address (bullpen_symbol finds
   mssb-dtk symbols), bullpen_screenshot to see the screen (start with video="Metal").
4. bullpen_finish_game to take pitches until the game ends, then bullpen_stat_file to read the stat file
   the tracker wrote. Save states (bullpen_save_state / bullpen_load_state) are good for trying inputs,
   but loading one confuses the stat tracker: record stat files from a fresh bullpen_start.
5. Menus: bullpen_start without a HUD boots to the main menu. bullpen_start_exhibition presses
   through the menus into a game against the CPU; bullpen_enter_mode starts Toy Field, a minigame
   or Practice. In any game bullpen_pause opens the pause menu (only between pitches, before the
   windup), bullpen_pause_select picks an item, and bullpen_quit quits to the main menu as a player
   does, returning the stat files the quit wrote (quit.* and the normal ones).
6. To play frame by frame: bullpen_look sees the whole game, and bullpen_act holds pads, runs and looks in one call,
   with either side on autopilot if you like. For two human teams make the HUD with human="both".
   bullpen_snapshot and bullpen_restore go back to a moment; bullpen_search finds inputs that reach a goal from
   it; bullpen_luck sets the game's luck; bullpen_movie keeps every input in a file that plays back exactly.
Runs are deterministic: the same HUD and inputs replay the same game.
"""

server = MCPServer("bullpen", instructions=INSTRUCTIONS)
_lock = threading.Lock()
_pen: Bullpen | None = None
_work = Path(tempfile.mkdtemp(prefix="bullpen-mcp-"))


def _tool():
    """server.tool(), but Bullpen's own errors reach the agent: the SDK hides the text of any
    exception that isn't a ToolError."""
    register = server.tool()

    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except (BullpenError, ValueError) as err:
                raise ToolError(str(err)) from err
        return register(wrapper)
    return deco


def _need() -> Bullpen:
    if _pen is None or _pen.proc is None or _pen.proc.poll() is not None:
        raise BullpenError("no emulator is running; call bullpen_start first")
    return _pen


def _addr(a: Any) -> int:
    return int(a, 0) if isinstance(a, str) else int(a)


@_tool()
def bullpen_start(hud: str | None = None, video: str = "Null", binary: str | None = None,
              paused: bool = False) -> dict:
    """Start the emulator, optionally booting into the game state in a HUD file.

    video: "Null" (fastest, no screenshots) or "Metal"/"OGL" (screenshots work).
    binary: a dolphin-emu-nogui build to use instead of the default (e.g. to compare builds).
    Stops any emulator this server already runs.
    """
    global _pen, _forced
    with _lock:
        if _pen is not None:
            _pen.close()
        _players.clear()
        _forced = None
        pen = Bullpen(hud=hud, video=video, paused=paused, log_dir=_work)
        if binary:
            pen.binary = Path(binary)
        _pen = pen.start()
        st = _pen.status()
        if hud:
            msb.wait_for_game_start(_pen)
            st["game"] = msb.read_state(_pen).to_dict()
        return st


@_tool()
def bullpen_stop() -> str:
    """Stop the emulator."""
    global _pen
    with _lock:
        if _pen is not None:
            _pen.close()
            _pen = None
    return "stopped"


@_tool()
def bullpen_status() -> dict:
    """The emulator's state (paused/running, frame, user and stat folders)."""
    with _lock:
        return _need().status()


@_tool()
def bullpen_state() -> dict:
    """The game's situation: inning, outs, count, score, runners, control and pitcher states."""
    with _lock:
        s = msb.read_state(_need())
        d = s.to_dict()
        d["summary"] = s.short()
        return d


@_tool()
def bullpen_run(frames: int | None = None, until: list[dict] | None = None, mode: str = "any",
            watch: list[dict] | None = None, timeout: float = 300) -> dict:
    """Run the game, then pause it.

    frames: how many frames to run (60 a second). until: conditions such as
    [{"addr": "0x80892AAA", "size": 1, "op": "==", "value": 9}] (ops ==, !=, <, <=, >, >=, & and
    changed); the run stops when any holds (mode "all": when all do) or after `frames`.
    watch: [{"addr", "size"}] to get a trace of every change to those addresses.
    """
    with _lock:
        return _need().run(frames=frames, until=until, mode=mode, watch=watch, timeout=timeout)


@_tool()
def bullpen_read(addr: str, size: int = 1, type: str | None = None, count: int | None = None) -> dict:
    """Read memory. addr like "0x80892AAA"; size 1/2/4 or type u8/s8/u16/s16/u32/s32/f32;
    count to read an array."""
    with _lock:
        value = _need().read(_addr(addr), size=size, type=type, count=count)
        return {"addr": addr, "value": value}


@_tool()
def bullpen_write(addr: str, value: float, size: int = 1, type: str | None = None) -> dict:
    """Write memory (size 1/2/4 or type). Changes the game, so a test that writes isn't natural play."""
    with _lock:
        return {"addr": addr, "value": _need().write(_addr(addr), value, size=size, type=type)}


@_tool()
def bullpen_press(port: int, buttons: list[str], frames: int = 3, stick: list[int] | None = None) -> dict:
    """Press buttons on a controller for a few frames, then release (applies when the game runs).

    port 0-3 (0 = controller 1). Buttons: A B X Y Z L R START UP DOWN LEFT RIGHT.
    stick: [x, y], 0-255, 128 centered (y 255 = up).
    """
    with _lock:
        return _need().press(port, buttons, frames=frames, stick=stick)


@_tool()
def bullpen_pad_script(port: int, steps: list[dict], append: bool = False) -> dict:
    """Queue controller states: [{"frames": 5, "buttons": ["A"], "stick": [128, 255]}, ...]."""
    with _lock:
        return _need().pad_script(port, steps, append=append)


@_tool()
def bullpen_pad(port: int, buttons: list[str] | None = None, stick: list[int] | None = None,
            cstick: list[int] | None = None) -> dict:
    """Hold a controller state until changed (bullpen_pad_clear releases it)."""
    with _lock:
        return _need().pad(port, buttons, stick, cstick)


@_tool()
def bullpen_pad_clear(port: int | None = None) -> dict:
    """Release a controller (or all of them)."""
    with _lock:
        return _need().pad_clear(port)


@_tool()
def bullpen_play_step(do: str = "take", delay: int = 20, stick: list[int] | None = None,
                  button: str = "A", star: bool = False, pull_back: bool = False,
                  pitch: str | None = None, curve: str | None = None, wait: int = 0,
                  mound: int = 0) -> dict:
    """Play one pitch as the batter on controller 1: do "take", "swing" (A `delay` frames after the
    pitch leaves the hand; star holds R for a star swing), "bunt" (B from the windup; pull_back
    fakes it), "steal" (every runner goes on the windup) or "pickoff" (the CPU pitcher throws over
    while the runners break, so a runner is usually out). When the human's team is in the field it
    pitches instead: pitch "curve", "change-up", "slider", "perfect" or "star", curve "left" or
    "right", after moving on the mound for `mound` frames (negative is D-pad left) and waiting
    `wait` frames, which changes what a CPU batter does. Returns the state before and after and what happened during the play."""
    step: dict = {"do": do}
    if do == "swing":
        step.update(delay=delay, button=button, star=star)
        if stick:
            step["stick"] = stick
    if do == "bunt":
        step["pull_back"] = pull_back
    if pitch:
        step.update(pitch=pitch, curve=curve)
    if wait or mound:
        step.update(wait=wait, mound=mound)
    with _lock:
        return play.play_step(_need(), step)


@_tool()
def bullpen_swing(contact_frame: int = 6, kind: str = "slap", direction: str = "none",
                  stick: str = "none", aim: float | None = None, box_x: float | None = None,
                  middle: bool = False, port: int = 0, pitch_from: int | None = None, pitch_kind: str = "curve",
                  star: bool = False) -> dict:
    """Swing as the batter (controller `port`; 0 is controller 1) so contact lands on swing
    frame `contact_frame`. In a game between two humans, pitch_from is the pitching team's
    controller: it throws a pitch_kind pitch first (see bullpen_throw). star: hold R for a star
    swing (needs star skills and stars; the result says whether the game made it one).

    Call before the pitch is released. kind "slap" (frames 2-10) or "charge" (3-9, A held from the
    windup). direction "none", "pull" or "push": the stick through the swing; stick "up"
    keeps the ball down, "down" lifts it. box_x: the exact spot in the box to stand (from
    bullpen_hit_menu), or aim: a
    contactQualityAbsolute to stand for (100 dead centre, a perfect; lower toward the plate,
    higher away), reached by walking the box with the D-pad during the pitch. middle: the CPU
    throws its batting-practice pitch. Returns the contact frame, contact type and quality and
    the hit's angles as the game recorded them; on contact the ball is live: follow with
    bullpen_trace_play."""
    with _lock:
        pen = _need()
        if pitch_from is not None:
            batting.pitch(pen, pitch_from, pitch_kind)
        return batting.swing(pen, contact_frame, kind=kind, direction=direction, stick=stick,
                             aim=aim, box_x=box_x, middle=middle, port=port, star=star).to_dict()


@_tool()
def bullpen_hit_menu(goal: dict | None = None, limit: int = 15) -> dict:
    """Every hit the human batter can make off the next CPU pitch, worked out from its random
    numbers: plays the pitch from a save state, puts the game back, and flies each swing. Call it at
    PRE_PITCH, then pass a hit's `args` to bullpen_swing. If the pitch is in flight already, it
    reads this one instead, without a save state.

    goal: limits on the hit, e.g. {"outcome": "home_run"}, {"horizontal": [10, 30], "vertical":
    [15, 30], "power": [120, 200], "distance": [60, 90], "fair": true, "land_near": [x, z, radius]}.
    Angles are degrees: 0 is up the middle and level, + is toward left field and up."""
    with _lock:
        pen = _need()
        flying = pen.read(msb.A.PitcherActionState) == msb.IN_AIR
        coming = batting.forecast(pen) if flying else tas.scout(pen)
        found = coming.menu(hits.Goal.parse(goal or {}), limit=limit)
        args = (lambda h: h.choice.swing_args()) if flying else coming.swing_args
        return {"pitch": coming.to_dict(), "hits": [{**h.to_dict(), "args": args(h)} for h in found]}


@_tool()
def bullpen_rng(horizontal: float | None = None, vertical: float | None = None,
                power: float | None = None, angle_within: float = 1.0, power_within: float = 3,
                limit: int = 10) -> dict:
    """The game's random numbers now. With a wanted hit too (degrees and power), the swings that can
    make it for the batter and pitcher up now, the numbers each needs, and whether they can come
    up. Before the release the pitch is taken to be a curve."""
    with _lock:
        pen = _need()
        now = rng.read_rng(pen)
        out: dict = {"now": now.to_dict()}
        if any(v is not None for v in (horizontal, vertical, power)):
            goal = hits.Goal.near(horizontal, vertical, power, angle=angle_within,
                                  power_by=power_within)
            found = hits.solve(batting.read_at_bat(pen), goal)
            out["swings"] = [s.to_dict() for s in found[:limit]]
        return out


@_tool()
def bullpen_batter_plan() -> dict:
    """What the CPU batter has decided for this pitch: its swing (take means it won't swing), the
    pitch it expects, a bunt or steal; and once the pitch is released, whether it was fooled, the
    frame it starts to swing on, and whether it is taking."""
    with _lock:
        return asdict(tas.read_batter_plan(_need()))


@_tool()
def bullpen_find_hit(hud: str, goal: dict, plan: list[dict] | None = None,
                     workers: int | None = None) -> dict:
    """Search throwaway emulators for a pause and a swing that give the human batter this hit
    (a goal as in bullpen_hit_menu) after the plan's steps, checked from a fresh boot. Returns the
    step to add to the plan and what it gave. Takes about a minute."""
    step, outcome = tas.find_hit(hud, goal, plan or [], workers=workers)
    return {"step": step, "outcome": outcome}


@_tool()
def bullpen_find_out(hud: str, want: str = "strikeout", plan: list[dict] | None = None,
                     workers: int | None = None) -> dict:
    """Search throwaway emulators for the human pitcher's pitches, waits and mound positions that
    get the CPU batter out: want "strikeout", or "weak" for a weak hit fielded for an out. Checked
    from a fresh boot. Returns the steps to add to the plan and what they gave. Takes a minute or
    more."""
    steps, outcomes = tas.get_out(hud, want, plan or [], workers=workers)
    return {"steps": steps, "outcomes": outcomes}


@_tool()
def bullpen_throw(port: int = 1, kind: str = "curve", curve: str | None = None) -> dict:
    """Pitch for a human pitcher on controller `port` (the fielding team's), from the pitcher set
    on the mound: kind "curve" (A), "change-up" (A with D-pad down), "slider" (A held 16+ frames,
    let go early in the windup), "perfect" (let go in the windup's last 15 frames),
    "over-charged" (A held through the release: the game throws a slider at a random charge),
    "star" (A with R; costs stars) or "charged star" (a star pitch with A held through the
    release, which the stat file calls Charged Captain Star). curve "left"/"right" bends it in flight. Returns at the release with what
    the game threw and the team's stars before and after; fails if the game threw something else."""
    with _lock:
        return batting.pitch(_need(), port, kind, curve=curve).to_dict()


@_tool()
def bullpen_bunt(port: int = 0, aim: float | None = None, middle: bool = False,
                 pull_back: bool = False) -> dict:
    """Bunt as the batter on controller `port`: B from the windup, kept out until the ball meets the
    bat or goes by. aim walks the box for a contact quality (as bullpen_swing). pull_back lets go
    while the ball is still far off, faking the bunt; the pitch is then judged as a take. Call
    before the pitch is released. On contact the ball is live."""
    with _lock:
        return batting.bunt(_need(), port=port, aim=aim, middle=middle,
                            pull_back=pull_back).to_dict()


@_tool()
def bullpen_pitch() -> dict:
    """The pitch in flight and the batter: frames until the ball crosses the batter, the
    predicted crossing x, pitch type and speed, the batter's box spot, contact size and swing."""
    with _lock:
        pen = _need()
        return {"pitch": asdict(batting.read_pitch(pen)), "batter": asdict(batting.read_batter(pen))}


@_tool()
def bullpen_fielders() -> list[dict]:
    """All nine fielders by position: place, hitbox, lockout, speed, jump, dive/catch state."""
    with _lock:
        return [asdict(f) for f in fielding.read_fielders(_need())]


@_tool()
def bullpen_ball() -> dict:
    """The ball: place, velocity, state (hit, held, thrown, loose), and the current throw."""
    with _lock:
        return asdict(fielding.read_ball(_need()))


@_tool()
def bullpen_trace_play(every: int = 1, fielders: bool = True, max_frames: int = 1800,
                       field_with: int | None = None, throw_to: str | None = "FIRST") -> dict:
    """Step the live ball one frame at a time from contact until the play is over, recording the
    ball and (with fielders) all nine fielders each frame, and each throw on the frame it's made:
    thrower, receiver, release point, speed, angle, the game's own frame estimate and the throw
    logic it used. every=n keeps one frame in n in the result. Call right after a swing made
    contact.

    field_with: the controller (0 or 1) of a human fielding team, for Bullpen to field well with
    it (fielding.GoodFielder: runs the selected fielder to the ball's path, sprints, dives and
    jumps by the game's catch rules, then throws to throw_to). The result's "fielding" has pyrio's
    plan for each position, the A presses and the catch."""
    with _lock:
        pen = _need()
        driver = fielding.GoodFielder(field_with, throw_to=throw_to) if field_with is not None else None
        out = fielding.trace_play(pen, max_frames=max_frames, fielders=fielders,
                                  driver=driver).to_dict(every)
        if driver is not None:
            log = asdict(driver.log)
            log.pop("steps")
            out["fielding"] = log
        return out


@_tool()
def bullpen_finish_game(max_pitches: int = 200) -> dict:
    """Take pitches until the game ends, then wait for the stat file. Returns its summary."""
    with _lock:
        pen = _need()
        path = play.finish_game(pen, max_pitches=max_pitches)
        stat = statfile.load(path)
        return {"stat_file": str(path), "summary": statfile.summarize(stat)}


@_tool()
def bullpen_stat_file(path: str | None = None, raw: bool = False) -> dict:
    """The latest decoded stat file the tracker wrote (or the one at `path`): a per-event summary,
    or the whole JSON with raw=True."""
    with _lock:
        p = Path(path) if path else statfile.latest(_need().stat_files_dir)
        if not p:
            return {"stat_file": None, "note": "no stat file yet; the tracker writes one when the game ends"}
        stat = statfile.load(p)
        return {"stat_file": str(p), "stat": stat} if raw else {"stat_file": str(p), "summary": statfile.summarize(stat)}


@_tool()
def bullpen_save_state(path: str) -> dict:
    """Save the emulator state to a file."""
    with _lock:
        return _need().save_state(path)


@_tool()
def bullpen_load_state(path: str) -> dict:
    """Load a saved state. The stat tracker doesn't follow loads: record stat files from a fresh start."""
    with _lock:
        return _need().load_state(path)


@_tool()
def bullpen_screenshot(path: str | None = None) -> Image:
    """A screenshot of the next frame (needs bullpen_start with video="Metal" or "OGL")."""
    with _lock:
        p = Path(path) if path else _work / f"shot_{_need().status()['frame']}.png"
        _need().screenshot(p)
        return Image(path=str(p))


@_tool()
def bullpen_make_hud(out_dir: str, innings_selected: int = 3, inning: int = 3, half: str = "top",
                 outs: int = 0, balls: int = 0, strikes: int = 0, runners: str = "none",
                 away_score: int | None = None, home_score: int | None = None,
                 lead: int | None = None, human: str = "away",
                 roster_away: list[str] | None = None, roster_home: list[str] | None = None,
                 stadium: str | None = None, batter: str | None = None,
                 pitcher: str | None = None, tag_set_id: int | None = None) -> dict:
    """Write a HUD (hud.json and decoded.hud.json) for an exact game situation, with pyrio.synthetic.

    runners: "none", "loaded", bases like "1,3", or who is on them, "1=Toad(R),3=Mario". Give the
    score as away_score and home_score, or as lead (home minus away: 0 tied, -1 away up by one).
    human: "away" or "home", the side the Bullpen player takes against the CPU, or "both": controller 1 (port 0)
    then has the away team and controller 2 (port 1) the home team. Rosters are 9
    names in batting order. batter and pitcher put those characters at the plate and on the
    mound. tag_set_id is the game mode, whose rules (duplicate characters, superstars, bans)
    the teams follow; the lobby must be in the same mode for the client to load the file.
    """
    if (away_score is None) != (home_score is None):
        raise ValueError("give both away_score and home_score, or neither")
    score = (away_score, home_score) if away_score is not None else None
    if human not in ("away", "home", "both"):
        raise ValueError("human is away, home or both")
    sides = {"away": ("Bullpen", "CPU"), "home": ("CPU", "Bullpen"), "both": ("Bullpen", "Bullpen 2")}[human]
    path = hudmod.make_hud(Path(out_dir), innings_selected=innings_selected, inning=inning, half=half,
                           outs=outs, balls=balls, strikes=strikes, runners=runners, score=score,
                           lead=lead, roster_away=roster_away, roster_home=roster_home,
                           stadium=stadium, away_player=sides[0], home_player=sides[1],
                           batter=batter, pitcher=pitcher, tag_set_id=tag_set_id)
    import json
    d = json.loads((path.parent / "decoded.hud.json").read_text())
    return {"hud": str(path), "away": d["Away Score"], "home": d["Home Score"],
            "plays": (path.parent / "plays.txt").read_text().splitlines()}


@_tool()
def bullpen_symbol(query: str, limit: int = 20) -> list[dict]:
    """Find mssb-dtk symbols by name and their address in the running game: main.dol, and every
    section of whichever REL is loaded (the menus REL on a menu, the game REL in a game)."""
    with _lock:
        return symbols.lookup(query, limit, pen=_pen)


@_tool()
def bullpen_logs(lines: int = 60) -> dict:
    """The tail of the emulator's stdout (the stat tracker's log) and stderr."""
    with _lock:
        pen = _need()
        return {"stdout": pen.stdout_tail(lines), "stderr": pen.stderr_tail(lines)}


@_tool()
def bullpen_start_exhibition(port: int = 0) -> dict:
    """From the main menu (bullpen_start with no HUD), press A through every menu to an exhibition
    game against the CPU with the defaults. Returns the state at the first pitch."""
    with _lock:
        pen = _need()
        menus.wait_for_main_menu(pen)
        return menus.start_exhibition(pen, port).to_dict()


@_tool()
def bullpen_enter_mode(mode: str, port: int = 0) -> dict:
    """From the main menu, start "toy field", "minigames" or "practice" with the menus' defaults.
    Returns the mode and the stat files written so far (none are expected outside games)."""
    with _lock:
        pen = _need()
        menus.wait_for_main_menu(pen)
        menus.enter_mode(pen, mode, port)
        files = sorted(p.name for p in pen.stat_files_dir.glob("*.json")) if pen.stat_files_dir.exists() else []
        return {"mode": mode, "stat_files": files}


@_tool()
def bullpen_pause(port: int = 0) -> dict:
    """Pause from controller `port` (a human team's): only between pitches, before the windup.
    Returns the pause menu: who paused, its items and the cursor."""
    with _lock:
        return menus.pause(_need(), port).to_dict()


@_tool()
def bullpen_pause_select(item: str, port: int = 0) -> dict:
    """With the pause menu open, pick an item: "return to game", "swap positions" (fielding team
    only), "control options", "how to play" or "return to main menu" (bullpen_quit confirms it)."""
    with _lock:
        return menus.pause_select(_need(), item, port).to_dict()


@_tool()
def bullpen_quit(port: int = 0, already_paused: bool = False) -> dict:
    """Quit the game as a player does: pause (unless already paused), Return to Main Menu, Yes.
    Returns the stat files the quit wrote once the main menu is back."""
    with _lock:
        files = menus.quit_to_main_menu(_need(), port, already_paused=already_paused)
        return {"stat_files": [str(f) for f in files]}


# ---- Playing by program: one look, frame-exact inputs, movies, luck, search and autopilots

_players: dict[int, Any] = {}
_forced: Any = None


def _pads(pads: dict[str, dict | None] | None) -> dict[int, dict | None]:
    out: dict[int, dict | None] = {}
    for port, pad in (pads or {}).items():
        if port not in ("0", "1", "2", "3"):
            raise ValueError(f"pads go by controller, 0 to 3, not {port!r}")
        if pad is not None and set(pad) - {"buttons", "stick", "cstick", "l", "r"}:
            raise ValueError(f"a pad has buttons, stick, cstick, l and r, not {sorted(pad)}")
        out[int(port)] = pad
    return out


@_tool()
def bullpen_look(full: bool = False) -> dict:
    """The whole game at this frame: the phase (between: nothing to do; ready: pitch or move in the box; windup;
    pitch: the ball is on its way; live: field and run; over), score, count, runners, and what matters in that
    phase: the pitch and the swing frame a swing now would meet it on, or the ball and every fielder.
    x runs toward first base's side, z from home to second. full: every field there is."""
    with _lock:
        now = observe.look(_need())
        return now.to_dict() if full else now.brief()


@_tool()
def bullpen_act(pads: dict[str, dict | None] | None = None, frames: int = 1, autopilot: list[int] | None = None,
                until: list[dict] | None = None, until_phase_changes: bool = False, skip: bool = False,
                trail: int = 0) -> dict:
    """Hold these controllers, run, and look: the whole of one decision in one call.

    pads: by controller, {"0": {"buttons": ["A"], "stick": [255, 128]}, "1": null to let go}; one left out keeps what
    it had. frames: how long at most. Buttons: A B X Y Z L R START UP DOWN LEFT RIGHT; sticks 0-255, 128 centred.
    autopilot: controllers a rule-based player plays meanwhile (0 the away team's, 1 the home team's), so you can
    play one side, or only batting, or watch.
    until: stop once all of these hold, on any part of the full look: [{"see": "ball.state", "op": "==",
    "value": "HELD"}, {"see": "state.outs", "op": ">=", "value": 1}] (== != < <= > >= in).
    until_phase_changes: stop when the phase does. skip: then go past fades and replays to the next phase with
    something to do. trail: also give the look every so many frames on the way."""
    with _lock:
        pen = _need()
        held = _pads(pads)
        done = observe.when(until) if until else None
        flying = []
        for port in autopilot or []:
            if port in held:
                raise ValueError(f"controller {port} is on autopilot, so it can't take a pad too")
            flying.append(_players.setdefault(port, players.Solid(port)))
        now = observe.look(pen)
        phase, last, on_the_way = now.phase, now.frame + max(1, frames), []
        first = True
        while now.frame < last:
            if flying and now.phase not in ("between", "over"):
                now = env.tick(pen, now, flying, min(env.PACE.get(now.phase, 1), last - now.frame), held if first else {})
            else:
                n = last - now.frame
                if flying or done or until_phase_changes or trail:
                    n = min(n, trail or 1, 1 if done or until_phase_changes else n, 8 if flying else n)
                if flying:
                    held.update({p.port: None for p in flying})
                now = observe.step(pen, n, held if first or flying else None)
            first = False
            if trail and (now.frame - (last - max(1, frames))) % trail == 0:
                on_the_way.append(now.brief())
            if done and done(now) or until_phase_changes and now.phase != phase:
                break
        if skip:
            now = env.skip(pen, now)
        out = now.brief()
        if done:
            out["until_held"] = done(now)
        if trail:
            out["trail"] = on_the_way[-200:]
        return out


@_tool()
def bullpen_snapshot(name: str = "here") -> dict:
    """Keep the whole game as it is now, stat tracker included, to come back to with bullpen_restore. Each one takes
    about 90 MB until the emulator stops. Quicker than a save state, and safe for stat files."""
    with _lock:
        return _need().snapshot(name)


@_tool()
def bullpen_restore(name: str = "here") -> dict:
    """Go back to a snapshot, as if nothing since had happened, and look."""
    with _lock:
        pen = _need()
        pen.restore(name)
        _players.clear()
        return observe.look(pen).brief()


@_tool()
def bullpen_movie(path: str, do: str = "save", check_every: int = 0) -> dict:
    """Every input to the game so far, frame by frame, in a text file. do="save" writes it. do="play" stops this
    emulator, boots a fresh one the way the movie's was and plays it, checking the game goes as it did (save with
    check_every=60, say, to know where an edited one first differs); you're left where it ends. The file's
    format, for editing it, is at the top of bullpen/movie.py: each line is a number of frames and what's held."""
    global _pen, _forced
    if do not in ("save", "play"):
        raise ValueError("do is save or play")
    with _lock:
        if do == "save":
            m = movie.Movie.of(_need())
            if check_every:
                with m.emulator() as other:
                    m.play(other, check_every=check_every)
            return {"movie": str(m.save(path)), "frames": len(m)}
        m = movie.Movie.load(path)
        if _pen is not None:
            _pen.close()
        _players.clear()
        _forced = None
        _pen = m.emulator(log_dir=_work).start()
        m.play(_pen)
        return {"frames": len(m), "checked": len(m.checks), **observe.look(_pen).brief()}


@_tool()
def bullpen_luck(seed: int | None = None, numbers: list[int] | None = None, force: dict[str, int] | None = None,
                 find: str | None = None) -> dict:
    """The game's luck. It has two numbers, stepped by a fixed rule each frame, and every hit's direction, height
    and power comes from the first on the frame of contact: the same inputs always have the same luck.

    seed: give the game another luck, the same for the same seed. numbers: set the two directly (0-32767).
    force: decide what a function's draws give until changed, such as {"calculateBobble": 0}, which drops
    the next ball that could be;
    {} stops. find: list the functions that draw, by part of the name. Gives the numbers now and for the next frames."""
    global _forced
    with _lock:
        pen = _need()
        out: dict = {}
        if find is not None:
            out["draws"] = [s.name for s in rng.sites(pen) if find.lower() in s.name.lower()]
        if force is not None:
            if _forced is not None:
                _forced.__exit__(None, None, None)
                _forced = None
            if force:
                forcing = rng.forced(pen, force)
                out["forced"] = [s.name for s in forcing.__enter__()]
                _forced = forcing
        if seed is not None:
            rng.seed(pen, seed)
        if numbers is not None:
            rng.write(pen, *numbers)
        now = rng.read(pen)
        return {**out, "numbers": list(now), "next": [list(rng.advance(*now, frames=n)) for n in range(1, 6)]}


@_tool()
def bullpen_search(goal: list[dict], ports: list[int], frames: int = 240, closer: dict | None = None,
                   seconds: float = 40, tries: int = 2000, enough: int | None = None, seed: int = 0,
                   workers: int | None = None, apply: bool = False, save: str | None = None) -> dict:
    """Look for inputs that reach a goal from this very moment, as soon as possible, trying many at once in emulators
    of their own. The game here stays put, unless apply plays the answer in it.

    goal: conditions as bullpen_act's until, e.g. [{"see": "state.outs_during_play", "op": ">", "value": 0}].
    closer: how to tell a near miss: {"see": "runners.0.along", "toward": 4}. ports: whose inputs to look for
    (0 the away team's controller, 1 the home team's); the others hold nothing. frames: how far ahead.
    enough: stop once it's reached in this many frames. save: write the answer as a movie.
    Gives the inputs as [frames, pad] for each controller, down to those that matter."""
    if closer is not None and set(closer) != {"see", "toward"}:
        raise ValueError('closer is {"see": ..., "toward": a number}')
    with _lock:
        pen = _need()

        def near(now: observe.Look) -> float:
            v = now.get(closer["see"])
            return float("-inf") if v is None else -abs(float(v) - closer["toward"])
        here = movie.Movie.of(pen)
        target = search.reach(observe.when(goal), near if closer else None)
        target([observe.look(pen)])     # say what's wrong with a condition before starting anything
        with fork.Fork(movie=here, workers=workers) as f:
            found = search.search(f, target, ports=ports, frames=frames, seconds=seconds, tries=tries, seed=seed,
                                  enough=None if enough is None else (1, -enough), every=2)
        if save:
            found.movie.save(save)
        out = {"reached": found.reached, "in_frames": found.frames, "tries": found.tries, "seconds": found.seconds,
               "inputs": {str(port): [[n, None if pad == movie.NEUTRAL else
                                       {k: v for k, v in movie.unpack(pad).items() if k in ("buttons", "stick")}]
                                      for n, pad in line] for port, line in found.lines.items()},
               "then": found.looks[-1].brief()}
        if apply:
            found.movie.after(len(here)).play(pen)
            _players.clear()
        return out


@_tool()
def bullpen_match(games: int = 4, innings: int = 1, seed: int = 0, out: str | None = None) -> dict:
    """Play whole games between two rule-based players, in emulators of their own, with other teams, stadiums and luck
    for each seed, and check each stat file against the game. Nine innings take minutes, one under one. out: a folder
    for the movie and stat file of any game with a problem."""
    from . import match
    results = {}
    for n, m in match.series(games, innings=innings, seed=seed, out=Path(out) if out else None):
        results[str(n)] = str(m)
    return results


def main() -> None:
    try:
        server.run()
    finally:
        if _pen is not None:
            _pen.close()


if __name__ == "__main__":
    main()
