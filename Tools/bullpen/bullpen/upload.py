"""From the game to the website: uploads games to a Rio Web on this machine and checks that what comes
back through pyrio is what the stat file says.

    python -m bullpen.upload [name ...]           the kept games, or some of them
    python -m bullpen.upload --runs <folder>      games already played, e.g. by python -m bullpen.test
    python -m bullpen.upload --client             only the games the client uploads itself

Two parts:
 - The client's own upload: a game from the menus and one resumed from a HUD, played by two accounts in a
   game mode, sent by the client. Rio Web keeps the whole of the first. Of a resumed game it keeps the
   result alone, on purpose, so for that one this checks the ladder.
 - Every kept game's upload, sent again as a game played from the start by two people. Those are the plays
   Rio Web has to store: each kind of result, out, star, quit and character.
See rio_web.py for the server; nothing leaves the machine.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import capture, games, play
from .client import Bullpen, BullpenError, _default_binary
from .rio_web import LocalRioWeb

LANDING = ("power", "vertical_angle", "horizontal_angle", "contact_absolute", "contact_quality", "rng", "velocity",
           "location", "landing_location", "max_height", "hang_frames", "input_direction", "charge_power_up",
           "charge_power_down", "swing_frame", "bat_location", "contact_type", "swing", "pitch_type", "charge_type",
           "result", "batter", "pitcher", "batting_hand", "pitching_hand", "chemistry_links_on_base", "fielder",
           "fielder_position", "fielder_location", "fielder_jumped", "manual_select")
# What /stats/ doesn't report (pyrio's StatRow says so)
NOT_SERVED = {"batting.bunts", "pitching.earned_runs", "pitching.home_runs_allowed"}


def _same(a, b) -> bool:
    if isinstance(a, (tuple, list)) and isinstance(b, (tuple, list)):
        return len(a) == len(b) and all(map(_same, a, b))
    if isinstance(a, float) or isinstance(b, float):
        return a is not None and b is not None and math.isclose(a, b, rel_tol=1e-5, abs_tol=1e-6)
    return a == b


def _batted_ball(event) -> dict:
    """The event as landing_data() names it."""
    c, p, f = event.contact, event.pitch, event.fielding
    return {
        "power": c.power, "vertical_angle": c.vertical_angle, "horizontal_angle": c.horizontal_angle,
        "contact_absolute": c.absolute, "contact_quality": c.quality, "rng": c.rng, "velocity": c.velocity,
        "location": c.location, "landing_location": c.landing_location, "max_height": c.max_height,
        "hang_frames": c.hang_frames, "input_direction": c.input_direction,
        "charge_power_up": c.charge_power_up, "charge_power_down": c.charge_power_down,
        "swing_frame": c.swing_frame, "bat_location": p.bat_location, "contact_type": c.type, "swing": p.swing,
        "pitch_type": p.type, "charge_type": p.charge_type, "result": event.result, "batter": event.batter,
        "pitcher": event.pitcher, "batting_hand": event.batter_spot.batting_hand,
        "pitching_hand": event.pitcher_spot.fielding_hand,
        "chemistry_links_on_base": event.state.chemistry_links_on_base,
        "fielder": f and f.spot.character, "fielder_position": f and f.position,
        "fielder_location": f and f.location, "fielder_jumped": f and f.jumped,
        "manual_select": f and f.manual_select,
    }


def compare(game, rio, players: tuple[str, str]) -> list[str]:
    """What Rio Web says differently from the stat file: game is pyrio's read of the file, rio its
    client on the server, and players the away and home accounts."""
    from pyrio import Side
    wrong = []

    def check(what, web, file):
        if not _same(web, file):
            wrong.append(f"{what}: the site has {web}, the stat file {file}")

    rows = [g for g in rio.games(limit_games=None, include_linescore=True) if g.game_id == game.id]
    if len(rows) != 1:
        return [f"/games/ lists the game {len(rows)} times"]
    row = rows[0]
    for name in ("stadium", "innings_played", "innings_selected"):
        check(name, getattr(row, name), getattr(game, name))
    for side, player in zip((Side.AWAY, Side.HOME), players):
        web, file = row.team(side), game.team(side)
        check(f"{side.name} player", web.player, player)
        check(f"{side.name} score", web.score, file.score)
        check(f"{side.name} captain", web.captain, file.captain.character)
        check(f"{side.name} roster", web.roster, tuple(s.character for s in file.roster))

    hits = {h.event_number: h for h in rio.landing_data(game_ids=[game.id])}
    events = {e.number: e for e in game.events if e.contact}
    check("events with contact", sorted(hits), sorted(events))
    for number in sorted(hits.keys() & events.keys()):
        file = _batted_ball(events[number])
        for name in LANDING:
            check(f"event {number} {name}", getattr(hits[number], name), file[name])

    stats = {(r.user, r.roster_spot): r for r in rio.stats(game_ids=[game.id], by_user=True, by_roster_spot=True)}
    for side, player in zip((Side.AWAY, Side.HOME), players):
        for spot in game.team(side).roster:
            r = stats.get((player, spot.index))
            if r is None:
                wrong.append(f"/stats/ has nothing for {player} {spot.index}")
                continue
            for part in ("batting", "pitching"):
                for name in getattr(spot, part).__dataclass_fields__:
                    if f"{part}.{name}" not in NOT_SERVED:
                        check(f"{player} {spot.index} {part}.{name}",
                              getattr(getattr(r, part), name, 0), getattr(getattr(spot, part), name))
    return wrong


def compare_stars(body: dict, web: LocalRioWeb) -> list[str]:
    """The star swings and star pitches Rio Web counts from the events, against the events."""
    want: Counter = Counter()
    for e in body["Events"]:
        if pitch := e.get("Pitch"):
            want[e["Half Inning"], e["Batter Roster Loc"], "star swings"] += pitch["Type of Swing"] == 3
            want[1 - e["Half Inning"], e["Pitcher Roster Loc"], "star pitches"] += pitch["Star Pitch"] == 1
    wrong = []
    for team, spot, swings, pitches in web.query(
            "SELECT team_id, roster_loc, offensive_star_swings, defensive_star_pitches FROM character_game_summary "
            f"WHERE game_id = {int(body['GameID'], 16)} ORDER BY 1, 2"):
        for name, got in (("star swings", swings), ("star pitches", pitches)):
            made = want[int(team), int(spot), name]
            if int(got) != made:
                wrong.append(f"{('away', 'home')[int(team)]} {spot} {name}: the site counts {got}, the events have {made}")
    return wrong


# ---- Kept games, sent as whole games ----

def upload_body(writes: list[capture.Write], web: LocalRioWeb) -> dict | None:
    """What the client sends for the game, as if two accounts had played it from the start."""
    sent = [w for w in writes if w.name == "populate_db"]
    if not sent:
        return None
    body = json.loads(sent[-1].text)
    # The players' keys are left out of a capture. Who plays which side doesn't matter here
    body |= {"Away Player": web.keys[0], "Home Player": web.keys[1], "TagSetID": web.tag_set, "Loaded from HUD": 0}
    return body


def send_runs(web: LocalRioWeb, runs: dict[str, list[capture.Write]]) -> dict[str, list[str]]:
    """Upload each run's game, and compare what the site has of it. {name: problems}"""
    import pyrio
    found: dict[str, list[str]] = {}
    sent = {}
    for number, (name, writes) in enumerate(sorted(runs.items())):
        body = upload_body(writes, web)
        if body is None:
            continue
        # Kept games share ids and times, and the site takes a game once
        body["GameID"] = f"{0x10000 + number:X}"
        # Rio Web turns away a game that ended early without a mercy, by design
        status, text = web.post("/populate_db/", body)
        found[name] = [] if status == 200 else [f"upload refused: {status} {text[:200]}"]
        if status == 200:
            sent[name] = body
    refused = {r.split("_")[1]: r for r in web.process()}
    names = tuple(p["name"] for p in web.seeded["players"])
    with web.pyrio() as rio:
        for name, body in sent.items():
            early = body["Innings Played"] < body["Innings Selected"] and \
                abs(body["Home Score"] - body["Away Score"]) < 10
            reason = refused.get(str(int(body["GameID"], 16)))
            if early != bool(reason and "Innings Played" in reason):
                found[name].append(f"the site refused it: {reason}" if reason else
                                   "the site took a game that ended early")
            elif not early:
                found[name] += [f"the site refused it: {reason}"] if reason else \
                    compare(pyrio.read_game(body), rio, names) + compare_stars(body, web)
    return found


# ---- The client's own uploads ----

def _hit(horizontal: int, vertical: int, power: int, **step) -> dict:
    return {"do": "at_bat", "pitch": "curve", "swing": {"aim": 100, "hit": [horizontal, vertical, power]}, **step}


# A whole game: a single, a steal, a home run, a double, a fly ball and a bunt; then both sides
# take pitches to the end, which the away team wins
FULL_GAME = [
    {"do": "menu_game", "players": 2},
    _hit(0x2C0, 60, 150, field={"throw_to": "SECOND"}),
    {"do": "at_bat", "pitch": "change-up", "steal": True},
    _hit(0x400, 0x180, 250),
    _hit(0x580, 220, 175),
    _hit(0x400, 0x300, 120),
    {"do": "at_bat", "pitch": "perfect", "bunt": {"aim": 100}},
]


def client_game(web: LocalRioWeb, folder: Path, *, hud: bool, binary: Path | None = None) -> list[str]:
    """Play a game to the end in the client, logged in as two players, and check what the site has."""
    import pyrio
    log = folder / ("client-hud" if hud else "client-menus")
    log.mkdir(parents=True)
    path = None
    if hud:
        from .hud import boot_hud
        path = boot_hud(log, innings_selected=3, inning=3, half="bottom", outs=1, runners="1", lead=-2,
                        home_player="Bullpen 2")
        # A HUD resumes only in the mode it was played in
        path.write_text(json.dumps(json.loads(path.read_text()) | {"TagSetID": web.tag_set}))
    pen = Bullpen(hud=path, log_dir=log, user_dir=log / "user", capture=log / "capture", rio_web=web.url,
                  rio_keys=web.keys, tag_set=web.tag_set, no_replays=True, binary=binary or _default_binary())
    with pen:
        play.play_plan(pen, [] if hud else FULL_GAME)
        play.finish_game(pen)
        pen.run(frames=60)
    writes = capture.load(log / "capture")
    body = [json.loads(w.text) for w in writes if w.name == "populate_db"]
    if len(body) != 1:
        return [f"the client made {len(body)} uploads"]
    refused = web.process()
    game = pyrio.read_game(body[0])
    # Uploads have the players' keys, which a capture leaves out, but the stat file has their names.
    # The game draws who's home, so it isn't always the second player
    file = next(json.loads(w.text) for w in reversed(writes)
                if w.group == "stat" and w.name.startswith("decoded."))
    names = (file["Away Player"], file["Home Player"])
    if sorted(names) != sorted(p["name"] for p in web.seeded["players"]):
        return [f"the stat file's players are {names}"]
    with web.pyrio() as rio:
        if refused:
            return [f"the site refused it: {refused}"]
        if game.tag_set_id != web.tag_set:
            return [f"the upload has game mode {game.tag_set_id}, not {web.tag_set}"]
        if not hud:
            return compare(game, rio, names)
        results = rio.tag_sets.ladder_games([web.seeded["tag_set_name"]])
        scores = sorted((game.away.score, game.home.score))
        # The game itself isn't stored, so the ladder has no id, sides or score for it, only who won
        winner = names[game.home.score > game.away.score]
        if not any(r.game_id is None and r.winner == winner for r in results):
            return [f"the ladder has no game won by {winner}, which ended {scores[1]}-{scores[0]}"]
        return []


def check_client(web: LocalRioWeb, folder: Path, binary: Path | None = None) -> dict[str, list[str]]:
    """Both of the client's own uploads. {name: problems}"""
    found = {}
    for hud in (False, True):
        name = "the client, " + ("resumed from a HUD" if hud else "from the menus")
        try:
            found[name] = client_game(web, folder, hud=hud, binary=binary)
        except BullpenError as e:
            found[name] = [str(e)]
    return found


def sort_known(found: dict[str, list[str]], kept: list[games.Game]) -> dict[str, tuple[list[str], list[str]]]:
    """Each game's (new problems, known bugs seen), going by what its game.json says is known."""
    by_name = {g.name: g for g in kept}
    return {name: games.known_problems(by_name[name], [("web", p) for p in problems], web=True)
            if name in by_name else (problems, []) for name, problems in found.items()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bullpen.upload", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="*")
    ap.add_argument("--runs", type=Path)
    ap.add_argument("--client", action="store_true")
    ap.add_argument("--jobs", type=int, default=6)
    a = ap.parse_args(argv)
    if missing := LocalRioWeb.missing():
        print(f"can't run: {missing}")
        return 2
    start = time.time()
    folder = Path(tempfile.mkdtemp(prefix="bullpen-upload-"))
    failed = 0
    try:
        with LocalRioWeb() as web:
            print(f"Rio Web up in {time.time() - start:.1f} s")
            results = {}
            if not a.names and not a.runs:
                results = check_client(web, folder)
            if not a.client:
                runs = {}
                if a.runs:
                    runs = {d.name: capture.load(d / "now" / "capture") for d in sorted(a.runs.iterdir())
                            if (d / "now" / "capture").is_dir()}
                else:
                    kept = [g for g in games.load_all() if not a.names or g.name in a.names]
                    with ThreadPoolExecutor(a.jobs) as pool:
                        for run in pool.map(lambda g: games.record(g, _default_binary(), folder / g.name, "now"), kept):
                            runs[run.game] = run.writes()
                results |= send_runs(web, runs)
            for name, (problems, known) in sort_known(results, games.load_all()).items():
                print(f"{'WRONG' if problems else 'known' if known else 'ok   '} {name}"
                      + (f": {'; '.join(known)}" if known else ""))
                for p in problems[:12]:
                    print(f"        {p}")
                failed += bool(problems)
            print(f"{len(results) - failed} of {len(results)} right in {time.time() - start:.0f} s")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
