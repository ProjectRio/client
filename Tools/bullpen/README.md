# Bullpen

Bullpen runs the Project Rio client headless and lets a script or an agent control it. It can:
- boot straight into any game situation, using a HUD file and the Fast Reset boot code
- run the game a set number of frames, or until memory conditions hold
- read and write memory
- press buttons on any controller
- take screenshots and save states
- read the stat files the client's tracker writes
- pitch every kind of pitch, swing star swings and bunt
- drive the menus: start a game from the main menu, enter other modes, pause and quit

Runs are deterministic: the same HUD and inputs replay the same game, frame for frame.

There are two halves:

- **In the client** ([Source/Core/Core/Bullpen.cpp](../../Source/Core/Core/Bullpen.cpp)): a control server in `dolphin-emu-nogui`, on when started with `--bullpen-port`. It speaks newline-delimited JSON on 127.0.0.1 and only knows frames, memory and pads. It hooks the client in three places:
  - the per-frame Rio hook (`RunRioFunctions`)
  - the GameCube controller poll (`SI_DeviceGCController::GetPadStatus`)
  - the NoGUI command line
  - with `--bullpen-capture`, every `File::WriteStringToFile` (to keep each stat file and HUD the tracker writes) and the stat tracker's three Rio Web sends (to keep their payloads)
- **In Python** ([bullpen/](bullpen/)): the game knowledge.

| Module | What it does |
|---|---|
| `client.py` | Launches the emulator with a throwaway user folder and talks to it |
| `msb.py` | Memory map, `read_state()`, and at-bat helpers (wait for the pitch, swing, steal) |
| `play.py` | Plays scripted at-bats, searches for inputs that produce a play, records a game's stat file |
| `batting.py` | Swings so contact lands on the swing frame you pick, aiming the batter in the box for a contact quality; star swings, bunts, and every kind of pitch for a human pitcher |
| `rng.py` | The game's random numbers: reads them, steps them ahead, predicts the next pitch's seeds |
| `hits.py` | Every hit some random numbers allow, and the random numbers a hit needs. No emulator needed |
| `tas.py` | Finds inputs for a wanted hit, strikeout or weak out from the random numbers |
| `menus.py` | The main menu, a fresh exhibition game, Toy Field, minigames and Practice, and the pause menu (pause, swap positions, quit) |
| `fielding.py` | Reads the fielders, the ball and throws, and traces a play frame by frame |
| `hud.py` | Makes scenario HUDs: `make_hud` plays a game up to the situation with [pyrio](https://github.com/ProjectRio/pyrio)'s `pyrio.synthetic`; `boot_hud` writes just the situation |
| `statfile.py` | Reads and summarizes stat files |
| `symbols.py` | Looks up mssb-dtk symbols and gives their address in the running game, for main.dol and whichever REL is loaded |
| `mcp_server.py` | The MCP server: one emulator kept between calls, for agents |
| `pr181.py` | Tests for ProjectRio PR #181's stat tracker fixes, on any number of builds |
| `moves_check.py` | Checks each pitch, swing, bunt, quit and mode against what the stat tracker records |
| `boot_check.py` | Checks Fast Reset boots against their HUD: who controls each side, the batter, the pitcher and every fielder |
| `compare.py` | Plays the kept games on two builds and reports every difference in the stat tracker's output |
| `capture.py` | Reads what `--bullpen-capture` kept: each stat file, HUD and Rio Web write, in order |
| `jsondiff.py` | Compares two JSON outputs, key order included, with the fields that change every run masked |
| `games.py` | The kept games in [games/](games/): their HUDs, plans and expectations |
| `scenarios.py` | Makes the kept games: finds each scenario's plan and checks it from a fresh boot |
| `coverage.py` | Which of the testing inventory's targets the kept games reach, and which none does (with how a game would get each), and the values each coded stat file field takes |
| `changes.py` | Change manifests: the changes a piece of work means to make, so each difference is intended or unexpected |
| `situations.py` | Tags each event of a game (inning, outs, runners, result, contact, pitch...) and ties each output write to its event |
| `report.py` | The report of a compare run: `report.html`, `report.md` to paste into a PR, `report.json` and `bullpen-report.zip` |
| `inventory.py` | The testing inventory ([inventory.json](inventory.json), [inventory.md](inventory.md)): every coded value, state machine path, branch and fixed bug of the stat tracker a game should reach, and the detectors that tell a run reached it |

## Build

Bullpen needs the NoGUI frontend. On macOS:

```bash
cmake -S . -B build-bullpen -G Ninja -DCMAKE_BUILD_TYPE=Release -DENABLE_NOGUI=ON -DENABLE_QT=OFF -DENABLE_VULKAN=OFF -DUSE_MGBA=OFF -DUSE_DISCORD_PRESENCE=OFF -DUSE_RETRO_ACHIEVEMENTS=OFF -DENABLE_ANALYTICS=OFF -DMACOS_CODE_SIGNING=OFF -DSKIP_POSTPROCESS_BUNDLE=ON -DCMAKE_POLICY_VERSION_MINIMUM=3.5
```

```bash
ninja -C build-bullpen dolphin-nogui
```

Run both from the repository root. The binary is `build-bullpen/Binaries/dolphin-emu-nogui`. Bullpen links `Data/Sys` next to it the first time it runs.

On Windows, build the NoGUI project of the Visual Studio solution (with Visual Studio 2022's MSBuild):

```powershell
MSBuild.exe Source\Core\DolphinNoGUI\DolphinNoGUI.vcxproj /p:SolutionDir=$PWD\Source\ /p:Configuration=Release /p:Platform=x64 /m
```

Run it from the repository root. The binary is `Binary\x64\DolphinNoGUI.exe`, next to the `Sys` folder it needs, so keep copies of other builds in that folder too.

## Install

```bash
python3 -m venv Tools/bullpen/.venv
```

```bash
Tools/bullpen/.venv/bin/pip install -e "Tools/bullpen[mcp]"
```

Run both from the repository root. On Windows the venv's programs are in `Tools\bullpen\.venv\Scripts`. Bullpen's one dependency is [pyrio](https://github.com/ProjectRio/pyrio) 1.1 or later (`projectrio` on PyPI), which makes the HUD files; the `mcp` extra is only for the MCP server.

## Use it from Python

```python
from bullpen import Bullpen, msb, play, hud

path = hud.make_hud("out/hud", innings_selected=3, inning=3, half="top", outs=2,
                    runners="1,3", lead=3)        # or score=(2, 5); home minus away
path = hud.make_hud("out/hud2", innings_selected=3, inning=3, half="top", outs=1,
                    runners="1=Toad(R),3=Mario", batter="Luigi", pitcher="Bowser",
                    tag_set_id=74)                # who is where, under a ranked mode's rules
path = hud.boot_hud("out/hud3", innings_selected=3, inning=3, half="top", outs=2,
                    runners="loaded", lead=4)     # just the situation, no game behind it

with Bullpen(hud=str(path)) as pen:
    msb.wait_for_game_start(pen)
    print(msb.read_state(pen).short())
    print(play.play_step(pen, {"do": "swing", "delay": 38, "middle": True}))
    print(play.finish_game(pen))            # the stat file the tracker wrote
```

`make_hud` plays a game up to the situation, so the box score, each player's stats and the score agree, the way a real game's HUD would. Use it when the test reads those, as a stat file check does when it adds the HUD's totals to the game's.

`boot_hud` writes only the fields the client's HUD loader reads (`MSB_HUDStateLoader.cpp`): teams, positions, the score, the count, the batter and who is on base. There's no box score, no previous event and no hits, and the score sits in the first inning. It takes the same situation arguments, plus `batter` (the batting slot at the plate; the runners are the batters before it). Rosters default to two fixed teams, and `seed` picks 18 other characters at random, for a search that wants other pitchers, fielders and runners. Use it when the test only needs the game to start in that situation: `boot_check`, and the PR #181 scenarios marked `boot=True`.

`Bullpen(video="Metal")` (or `"OGL"`) draws frames, so `pen.screenshot(path)` works. The default `"Null"` runs about 30× real time but draws nothing.

Settings come from environment variables, each with a default:

| Variable | What it sets | Default |
|---|---|---|
| `BULLPEN_BINARY` | The emulator binary | `build-bullpen/Binaries/dolphin-emu-nogui`, or `Binary/x64/DolphinNoGUI.exe` on Windows |
| `BULLPEN_ISO` | The game image | the Mario Superstar Baseball `.iso` in `../game` in the Rio workspace |
| `BULLPEN_DTK` | Your mssb-dtk checkout | `../mssb-dtk` |

## Swing timing

`batting.swing(pen, contact_frame, kind=, direction=, aim=, middle=)` picks the frame of the swing
the bat meets the ball on, so a test can send the ball where it wants. It follows the game
(mssb-dtk `batter.c`):

- Contact can only happen on the frame the ball crosses the batter, and only on a hittable frame of
  the swing: 2-10 for a slap, 3-9 for a charge (`hittableFrameInd`). That swing frame is the stat
  file's "Frame of Swing Upon Contact".
- The swing frame picks the horizontal angle range: early frames pull the ball, late ones go the
  other way. `direction` ("pull", "push") is the stick through the swing, read at contact.
- Contact quality comes from where the ball crosses relative to the batter's spot in the box, not
  from timing. `aim` is the `contactQualityAbsolute` to stand for: 100 is dead centre (a perfect),
  lower is toward the plate, higher away. The batter walks the box with the D-pad during the pitch,
  to within half a step (`box_move_speed`); a spot past the batter's reach is clamped.
- `swing` watches `framesUntilBallReachesBatterZ`, the game's own count of frames until the ball
  crosses the batter, and presses one frame early (`PRESS_LATENCY`, measured): pressing on the
  frame it reads `n` puts contact on swing frame `n`. A charge holds A from the windup.

```python
from bullpen import batting, fielding

s = batting.swing(pen, 3, direction="pull", aim=100, middle=True)   # pulled, perfect
print(s.contact_frame, s.contact_type, s.horizontal_angle, s.vertical_angle)
trace = fielding.trace_play(pen)                                     # the live ball, frame by frame
```

Checked on Mario (right-handed) and DK (left-handed), slap and charge, on the batting-practice
pitch and real ones: every frame asked for was the frame the game recorded.

## Pitching, star swings and bunts

`batting.pitch(pen, port, kind)` throws for a human pitcher, from the fielding team's controller, the
way `pitcher.c` reads the pad:

| kind | Input | The stat file says |
|---|---|---|
| `curve` | A | Curve |
| `change-up` | A with the D-pad down | ChangeUp |
| `slider` | A held 16 frames or more, let go early in the windup | Charge, Slider |
| `perfect` | A held, let go in the windup's last 15 frames | Charge, Perfect |
| `over-charged` | A held through the release (the game throws a slider at a random charge) | Charge, Slider |
| `star` | A with R held | Star Pitch 1 |
| `charged star` | A with R, A held through the release | Charge, Charged Captain Star, Star Pitch 1 |

`curve="left"` or `"right"` bends the pitch in flight. It returns at the release, so the batter can
still swing, with what the game threw and the team's stars, and raises if the game threw a
different pitch. Star pitches need star skills on, stars and pitcher stamina.

`batting.swing(..., star=True)` holds R as the swing starts, which makes it a star swing; the stars
go at contact. `batting.bunt(pen)` shows the bunt from the windup (B for 8 frames) and keeps it out
until the ball meets the bat or passes; `pull_back=True` lets go while the ball is still more than
15 frames out, as a CPU batter does when it fakes a bunt. The pitch then counts as taken.

```python
p = hud.make_hud("out/two", innings_selected=3, inning=1, half="top", outs=0, lead=0,
                 away_player="Bullpen", home_player="Bullpen2", star_skills=True, home_stars=5)
with Bullpen(hud=str(p)) as pen:
    msb.wait_for_game_start(pen); msb.wait_for_pitch_ready(pen)
    batting.pitch(pen, 1, "perfect")        # controller 2 pitches
    batting.bunt(pen, port=0)                # controller 1 bunts it
```

`play_step` takes them too: `{"do": "bunt"}`, `{"do": "swing", "star": true}`, and, when the
human's team is in the field, `{"pitch": "slider", "curve": "left"}`.

## Random numbers and TASes

`rng.py`, `hits.py` and `tas.py` read the game's random numbers ahead, so a search works out what a
pitch allows instead of waiting for luck.

**How the numbers work.** The game keeps three: RNG1 and RNG2, which step by a fixed rule every
frame, and RNG3, the frames since the pitch was set up. They are the stat file's RNG1-3.

- Every pitch reseeds them as it is set up, from their old values and two frame counters. Closing the
  pause menu sets the pitch up again, so **the length of a pause picks the next pitch's numbers**.
- A random draw changes RNG1 only. CPU pitchers and CPU batters draw; human ones don't.
- Dust, sprinting and moving around in the box don't touch them. Particles use a separate generator.
- After a while without draws, RNG1 can only hold a few values: 32,768 at first, 4,253 after 30
  frames, 542 in the end. RNG3 keeps counting, so the vertical angle keeps changing even then.
- Contact is on the same frame whatever the batter does, so every swing at a pitch gets the same
  numbers. The swing frame, stick, charge and spot in the box pick which hit they become.

**From the command line** (`python -m bullpen.tas`):

| Command | What it does |
|---|---|
| `menu --batter Mario --pitcher Bowser --rng 9282 2946 300` | Every hit those numbers allow. No emulator |
| `solve --batter Mario --pitcher Bowser --horizontal 20 --vertical 25 --power 130 --power-within 3` | The swings that can make the hit, the numbers each needs, and whether they can come up. No emulator |
| `hit --hud hud.json --goal '{"outcome": "home_run"}'` | A pause and a swing that make the hit |
| `out --hud hud.json --want strikeout` (or `weak`) | A human pitcher's pitches that get a CPU batter out |

**In a running game:**

```python
from bullpen import batting, tas
from bullpen.hits import Goal

coming = tas.scout(pen)                      # before the windup: plays the pitch, then rewinds
hits = coming.menu(Goal(distance=(80, 200), fair=True))
batting.swing(pen, **coming.swing_args(hits[0]))

batting.swing_for(pen, Goal(horizontal=(15, 40)))   # or decide at the release, with no save state
```

`forecast(pen)` and `swing_for` start at the release and use no save state, so they are safe while
recording. They use the game's guess of where the ball crosses, which can be 20 aim units off on a
curving pitch; `scout` knows the exact spot, and its menu only has spots the batter's steps reach. In a plan, a step is `{"do": "hit", "goal": {...}}`, or
`{"do": "hit", "swing": {...}}` as `tas.find_hit` returns it.

**Pitching to a CPU batter.** The batter draws its plan as the pitch is set up, its guess of the
location late in the windup, and its timing, stick and take-or-swing choice in the first 31 frames of
the pitch. So a human pitcher changes them by waiting, moving on the mound, or throwing something
else: `{"do": "take", "pitch": "slider", "wait": 12, "mound": -15}`. `tas.read_batter_plan(pen)` shows
the plan. `tas.get_out` tries pitches from save states and returns the ones that work.

The `weak` search fields the ball with `GoodFielder`, which needs pyrio 1.2 (`geometry.find_catch`).

Both searches replay what they find from a fresh boot before returning it. Each emulator takes about
600 MB, so set `BULLPEN_WORKERS` lower if the computer is short of memory.

## Menus, pausing and quitting

Without a HUD the client's Boot to Main code boots to the main menu. `menus.start_exhibition(pen)`
presses A through captain select, teammates, CPU level and the rest, so controller 1 plays the CPU
with the menus' defaults (about 1,800 frames). `menus.enter_mode(pen, "toy field")` does the same
for Toy Field, `"minigames"` and `"practice"`. Challenge stops on its map and isn't driven yet.

In any game, HUD-booted or not, `menus.pause(pen, port)` pauses from a human team's controller and
`menus.quit_to_main_menu(pen, port)` takes Return to Main Menu and Yes, as a player quits. It returns
the stat files the quit wrote: Rio writes `quit.*` and the normal files. That makes stat files
quick to collect: play a few pitches, then quit.

- The game only pauses between pitches, before the windup, and not while a model is still
  loading, which is often true for a few frames after the pitcher is set. `pause` presses START
  until it takes.
- Menus ignore input while they open, so the helpers steer by the game's own cursors
  (`pauseControl.cursor`, the menus REL's `menuCursors`) and check where they landed.
- The fielding team's pause menu has Swap Positions; the batting team's doesn't.
- The menus REL is loaded in the game REL's slot, so its symbols move. `symbols.rel_sections(pen)`
  reads each loaded REL's sections from the game's module list, and `symbols.lookup(name, pen=pen)`
  gives REL symbols their live address.

## Check the moves

```bash
Tools/bullpen/.venv/bin/python -m bullpen.moves_check --out bullpen-moves
```

Run from the repository root. It checks every pitch kind, star swings, bunts, Quitter Team for each
side quitting while batting and fielding (checklist s13), and that Toy Field, minigames and
Practice write no stat files (s17), each against the stat file, in about a minute and a half.

## Fielding traces

`fielding.trace_play(pen)` steps the live ball one frame at a time from contact until the play is
over, reading the ball (place, velocity, state, the current throw) and all nine fielders (place,
hitbox, lockout, speed, jump and dive state, catch animation, bobble) each frame. Each throw is also
recorded on the frame it's made: thrower and receiver, where it left the hand, its speed and angle
(with the release frame's air resistance and gravity taken back off), the game's own frame estimate,
the throw logic (`throwSpeedType`, chemistry, flicked) and the catch height the angle search aimed
for. Struct layouts are mssb-dtk's (`fielder_types.h`, `UnknownHomes_Game.h`).

## Human against human, fielded well

Give `make_hud` a name for both players (`away_player="Bullpen", home_player="Bullpen2"`) and both
teams are human: controller 1 (port 0) has the away team and controller 2 (port 1) the home team.
Bullpen then plays both sides: `batting.pitch(pen, port)` throws a plain pitch for the team in the
field, `batting.swing(..., port=)` bats, and `fielding.trace_play(pen, driver=GoodFielder(port))`
fields with the other controller.

`GoodFielder` steers whichever fielder the game has selected, every frame, from the game's own
predicted flight (`g_Ball.physicsSubstruct.futureCoordsAndDist`) and the game's rules
(`fielder.c`):

- **Auto-run handover.** For the first 180 frames the game runs the selected fielder at the ball
  itself. It hands over to the stick only when the stick points within 67.5 degrees of that run,
  or when B is held with the stick pushed.
- **Sprint.** B starts a sprint on its third press, each within 15 frames of the last. Speed then
  jumps to jogging speed and climbs to 1.4 times with more presses. A sprinting fielder can't stop
  by letting go of the stick: the sprint runs on for 15 frames after the last press and slows over
  20 more.
- **Catches.** A standing catch needs the ball, within the next 12 frames, inside the catch radius,
  below the catch height and coming at the fielder: within 90 degrees of head on. A fielder level
  with the ball, or behind it, doesn't catch it. So the driver stands on the ball's path just past
  the first point it can reach in time.
- **A.** One button for both: the game dives if its dive search finds a catch, and jumps otherwise.
  A fly ball is dived for only in its last 45 frames in the air.

It records pyrio's plan for every position one frame after contact (`geometry.find_catch` on the
same flight), what it pressed, and the catch, to compare. It works only while the selected fielder
is the one that can make the play: the game switches the selection itself.

**Holding the ball.** `GoodFielder(port, throw_to="FIRST", hold_until=fielding.runner_touched(3, 4))`
keeps the ball after fielding it until the runner from third touches home, then throws. While it
holds, `hold_stick=(dx, dz)` walks the fielder that way. Use it to step out of a runner's path:
a runner who reaches the fielder holding the ball is tagged out.

**A whole at-bat, both sides.** A plan step `{"do": "at_bat", ...}` plays one pitch with Bullpen
on both controllers. The fielding team's controller pitches (`"pitch"`), the batting team's swings
(`"swing"`, batting.swing's arguments) or bunts (`"bunt"`), and a GoodFielder fields (`"field"`,
its arguments, with `"hold": "runner 3 home"`). It works in either half, with a slap or a charge:
a charge holds A from the windup, so `batting.pitch(..., on_windup=)` starts it before the pitch
returns at the release. Builds with Boot To
Match from ProjectRio-Modding e2d0cf6 on have the HUD's outs on the board from the load, so the
first pitch after a Fast Reset boot can come at once. Older builds put the outs on 180 frames
after the start and skip them if a pitch comes first: on those, give the first pitch
`"wait": 200`.

Prefer this to playing the CPU. Against the CPU only the swing is ours and a play has to be
searched for; with both sides driven, the play is set up.

A frame can end with the CPU's data translation off (in an interrupt handler, say), where
`0x80...` isn't mapped. The client's server then reads and writes the game's RAM at its physical
address, for memory commands and for a run's watches and conditions alike, so a traced play
doesn't fail partway (a charge-swing play in testing hit one). The Python client also retries
memory commands at the physical address, for builds from before that.

## Use it from an agent (MCP)

With Bullpen installed as above:

```bash
claude mcp add bullpen -- "$PWD/Tools/bullpen/.venv/bin/python" -m bullpen.mcp_server
```

Run it from the repository root.

The tools:
- `bullpen_start` and `bullpen_stop`
- `bullpen_state`, `bullpen_run`, `bullpen_read` and `bullpen_write`
- `bullpen_press`, `bullpen_pad_script` and `bullpen_play_step`
- `bullpen_swing` (with `pitch_from`/`pitch_kind` for a human pitcher, `star` for a star swing), `bullpen_throw`, `bullpen_bunt` and `bullpen_pitch`
- `bullpen_trace_play` (with `field_with` to field for a human team), `bullpen_fielders` and `bullpen_ball`
- `bullpen_screenshot`, `bullpen_save_state` and `bullpen_load_state`
- `bullpen_finish_game` and `bullpen_stat_file`
- `bullpen_start_exhibition`, `bullpen_enter_mode`, `bullpen_pause`, `bullpen_pause_select` and `bullpen_quit`
- `bullpen_make_hud`, `bullpen_symbol` and `bullpen_logs`

The server's instructions describe the workflow.

## Compare the stat tracker's output between builds

Run this on any change to the stat tracker that shouldn't change what it writes, such as the Stats Level Up foundation steps (the split, the JSON writer, the module interface and the core record port):

```bash
Tools/bullpen/.venv/bin/python -m bullpen.compare --binary base=<build before the change> --binary new=<build with it> --out bullpen-compare
```

It plays every game in [games/](games/) on both builds, at the same time, and compares everything the tracker wrote:
- the stat files and quit files
- every write of `hud.json` and `decoded.hud.json` (two per event)
- the payloads for Rio Web: `populate_db`, `ongoing_post` and `ongoing_update`. Bullpen games are never submitted, so the tracker builds these only because Bullpen asks for them

Each output is compared write by write, in order:
- every value, and the order of every object's keys
- how many times each output was written, the order of the writes, and the frame each landed on

Only the fields that differ on every run are masked: `GameID`, `Date - Start`, `Date - End` and `Version`. Each is still checked for its form, and every output of a game must carry the same game id. Whitespace changes are listed as notes; `--strict` makes them failures.

It exits 1 on an unexpected difference. It also exits 1 on a game whose expectations fail, which means the game no longer makes the play it was kept for. The report is in `--out` (see [Proof of testing for a PR](#proof-of-testing-for-a-pr)), and each build's captured outputs are in `--out`/`<game>/<label>/capture`.

- **Intended changes.** A change manifest, `--changes <file>`, lists the changes the work means to make (below). `--allow "<output>:<path>"` accepts one change without a manifest, e.g. `--allow "*:Format Version"` for a key added at the top of every output, or `--allow "stat/decoded.*:Events/*/Pitch/Spin"`.
- **Check the check.** `--binary base=<build> --repeat 2` plays each game twice on one build: any difference means the runs aren't deterministic. A build with a deliberate change (a reordered key, a changed value) must fail.
- `--only <game>` plays just that game. `--recheck` compares the captures already in `--out` again, without playing.
- **The base build.** Build the commit before the change and copy the binary aside (on Windows, next to `Sys` in `Binary\x64`), then build the change. Both builds need this capture code, so the base must include Bullpen.

### Change manifests

Work that means to change the output keeps a manifest of what it changes in [changes/](changes/), e.g. `changes/fielder-throws.json`, and passes it with `--changes` (a file, or a name in that folder). [changes/README.md](changes/README.md) has every key, and [example.json](changes/example.json) is one to copy:

```json
{"name": "Fielder throws", "why": "The fielding module adds throw records",
 "categories": ["fielding"],
 "changes": [
   {"path": "stat/*:Events/*/Pitch/Contact/* Fielder/Throw*", "kinds": ["added"]},
   {"path": "*:Format Version", "kinds": ["changed"]}],
 "must_change": [{"game": "double_play", "path": "stat/decoded.*:Events/*/Pitch/Contact/* Fielder/Throw*"}],
 "release_notes": ["- Each fielder's throws on the play are recorded under `Throws`."]}
```

A path is `<output>:<path in it>`, with `*` patterns, as `--allow` takes. `kinds` limits an entry to `changed`, `added`, `removed`, `order` (keys reordered) or `duplicate`, or, for differences outside one output's JSON, `frame`, `writes` (written another number of times), `stream` (written by one build only), `text` or `sequence` (outputs written in another order). Each difference is then:
- **intended:** it matches `changes` or `must_change`;
- **unexpected:** it matches nothing, so the run fails;
- **intended but not seen:** a `must_change` no difference meets, which fails too. A fix that changes nothing, or misses its case, shows up this way. One whose game wasn't played is listed as not checked.

A manifest's `categories` choose the games to play: only those in its categories, and any `must_change` game, unless `--all-games`. Until the games have categories, every game is played. Its `release_notes` are Markdown lines for the release notes' *For Stat Tool Developers* section, shown in the report to copy into the release. Compare checks a manifest before playing anything: an unknown key or kind, a pattern that matches none of the outputs, or a `must_change` game that isn't kept is an error.

A refactor that should change nothing needs no manifest. `python -m unittest discover Tools/bullpen/tests` checks the sorting and the report on made-up outputs, without the emulator.

### Proof of testing for a PR

Every compare run writes its report beside the captures in `--out`:
- `report.html`: the whole report on one page, with its data embedded, to open in a browser;
- `report.md`: a summary to paste into the PR description or a comment;
- `report.json`: the same as data;
- `bullpen-report.zip`: the three, to attach to the PR. GitHub doesn't take `.html` as an attachment.

The report opens with the **verdict**: *no output changes*, *only intended changes*, *unexpected changes* (including intended changes not seen) or *failed* (a game couldn't be played, no longer makes its play, or wrote broken output). A run of only some games says so, so it can't pass for the full suite. Under the verdict:
- **Where it came from:** each build's version string, the commit and branch it was built from (and whether the tree was dirty), and its SHA-256; Bullpen's commit; a hash of the games; the manifest; the command; the date, OS and run time.
- **What changed:** one row per field, with list indices folded to `*`: whether it's intended, how many games and events it changed in, the situations it changed in (the tags most common among those events, from `situations.py`), and examples.
- **By game:** each game's events in order, with their tags, the changed ones marked and their differences.
- **Coverage:** how many of the testing inventory's targets the games reach, and the ones they don't.

The files name no paths on your machine and hold none of the captures, only the differences. The same builds and games make the same report apart from the date and the run times, so a reviewer can rerun the command and compare.

For a PR that changes the stat tracker:
1. Build the base (the PR's target) and the change, as above.
2. Run the full suite, with the manifest if the PR means to change the output:
   ```bash
   Tools/bullpen/.venv/bin/python -m bullpen.compare --binary base=<base build> --binary new=<PR build> --changes Tools/bullpen/changes/<work>.json --out bullpen-compare
   ```
3. Paste `report.md` into the PR, and attach `bullpen-report.zip`.

### The kept games

Each folder in [games/](games/) is a HUD to boot from, the inputs for each pitch, and what the decoded stat file must show (`game.json`), then the game is played out. Nothing is searched for when they run, so a run takes a few minutes.

To add a game, add a `Scenario` to `scenarios.py`. It needs a situation, a way to find its plan (a fixed plan, a search over swings or steals, or a search over whole games) and its expectations. Then make it:

```bash
Tools/bullpen/.venv/bin/python -m bullpen.scenarios --binary <build> make <name>
```

`make` finds the plan in throwaway emulators, then plays the game once from a fresh boot. It keeps the game only if the expectations hold. `scenarios list` shows which scenarios have a kept game. Make the games again (`make --again`) if a game code or Boot To Match change stops a plan making its play.

`python -m bullpen.coverage bullpen-compare` reads a compare run and says how many of the testing inventory's targets some game reaches, lists the missing ones by how a game would reach them (a scripted search, a recorded game, or a known gap), and gives the values each coded stat file field takes. The missing targets are where new games are needed. Each new module adds games for what it tracks.

### The testing inventory

[inventory.json](inventory.json) lists what a game should reach, in three kinds of item, by `source`:

- **tracker:** every value of every coded field the tracker writes (characters by role: batter, runner, pitcher, fielder), and the values of the enums it branches on. `--from-tracker` makes these.
- **sweep:** the tracker's state machine paths and branches, written by hand from reading `MSB_StatTracker.cpp`: every event state transition in `lookForTriggerEvents`, the game state paths, and the branches of `logPitch`, `logContactResult`, `logFinalResults`, `logRunnerEvents`, `onGameQuit`, the HUD writer and the ongoing game payloads. Each says where it is in the code and how a game reaches it.
- **bug:** fixed bugs, each with the kept games that keep it fixed. PR #181's five fixes are the first.

Each item has a class (`target`, `internal`, or `unreasonable` with the reason), categories (the games' own, plus `roster`), and for a target its `reach`: `search` if a scripted game can find it (scenarios.py), `record` if it takes a person's play (a `.dtm`), and `gap` for the known gaps (quits, netplay). Its detector tells from a run that the game reached it: a value in the stat file or a HUD write, the tracker's console messages in `emulator_stdout.log`, an event matching conditions, one of pr181's checks passing on the stat file, a captured write, or all of several. The docstring of [bullpen/inventory.py](bullpen/inventory.py) has their exact form. A sweep item the tracker gives no sign of has no detector and says what it `needs`, usually a Bullpen-only trace of state changes.

```bash
Tools/bullpen/.venv/bin/python -m bullpen.inventory --from-tracker   # after changing MSB_StatTracker
Tools/bullpen/.venv/bin/python -m bullpen.inventory --markdown       # after editing inventory.json
```

`--from-tracker` reads the enums and decode tables from `MSB_StatTracker.h`, finds where `getStatJSON` and `getHUDJSON` write each one, and regenerates its items, so a value added to a table shows up as a new item to reach. It also checks the tables against pyrio's enums, since pyrio reads these files, and checks every item's categories, reach and detector. To change a generated item's class, reason, categories or reach, put them in its `override`: regenerating keeps that, and `gap` and `notes`. Sweep and bug items are edited in the JSON by hand and left alone by regenerating; add them when a change to the tracker adds or changes a path, and a bug item when a PR fixes one. [inventory.md](inventory.md) is made from the JSON; don't edit it.

The coverage report counts the targets some game reaches, then lists the rest by table, each marked with its reach, so the `search` ones are the next scenarios to write and the `record` ones the next games to record.

### What the games don't cover

- **Quits.** The pause menu's Return to Main Menu can't be selected in Bullpen games, so no game writes a quit file.
- **Netplay.** Bullpen runs one client, so nothing covers the netplay game id handoff, netplay player names, `Netplay: 1`, or the HUD writes skipped on a desync.
- **Games started from the menus.** Every game boots from a HUD, so `Loaded from HUD` is always 1 and the pregame isn't tracked. Draft tracking will need games that start at the draft.
- **Submitted games.** The Rio Web payloads are captured but never sent, and Bullpen's games have a CPU player and no tag set.

## Test PR #181

```bash
Tools/bullpen/.venv/bin/python -m bullpen.pr181 --binary base=build-base/Binaries/dolphin-emu-nogui --binary pr=build-bullpen/Binaries/dolphin-emu-nogui --out bullpen-pr181
```

Each scenario:
1. boots a HUD in the top of the last inning with the home team ahead, so the play ends the game or leads to its end
2. finds inputs for the play in a throwaway emulator, or, with Bullpen on both teams, sets it up (`forced_third_out_bases_loaded`)
3. replays those inputs from a fresh boot on each build
4. checks the stat files

## Check a boot

Run this on any change to Boot To Match, the HUD loader or the boot payload:

```bash
Tools/bullpen/.venv/bin/python -m bullpen.boot_check --binary build-bullpen/Binaries/dolphin-emu-nogui --out bullpen-boot
```

It boots six HUDs: the top and the bottom half, with the human away, home, or against a second human. Each plays through the boot half into the next. At every pitch it checks these against the HUD:
- who pitches (the CPU with no input, or controller 1 or 2 on A) and whether the CPU bats
- the batter and the pitcher
- the character at each fielding position, in the game logic (`g_Fielders`) and in the models on the field

The match load picks the fielders' models separately from the game logic, so the logic can be right while the wrong team stands on the field. A check of who pitches, or of the logic alone, misses that.

## What to know

- **Bottom-half boots need the fixed Boot To Match.** Clients from before ProjectRio-Modding#21 boot a bottom-half CPU game with the pitchers' control backwards, in that half and every one after. Clients with #21 but not its follow-up put the home team's models in the field for the boot half. On those builds, boot the top half with 2 outs and take strike three.
- **Set up the play, don't search for it.** `make_hud` takes the exact score (`score`, `lead`), who is at the plate, on the mound and on base (`batter`, `pitcher`, `runners="1=Toad(R)"`), rosters, stadium and game mode (`tag_set_id`, which the lobby must match). Star meters and star chances are off unless asked for, since a star chance changes what the CPU does. Each HUD folder also gets the seed and the simulated game's play-by-play (`seed.txt`, `plays.txt`). A step with `"middle": true` makes the CPU throw the game's batting-practice pitch, straight down the middle with no pickoff. Then contact comes 35-44 frames after the release for any pitcher, and a take is a strike. `"pickoff"` makes the CPU throw over. When the human's team is in the field, every step pitches (A on controller 1, aimed with `"pitch_stick"`), so games run through every half and extra innings.
- **Searches and recordings run in parallel.** `play.find_step` splits the candidates over several throwaway emulators (`BULLPEN_WORKERS`, half the cores by default), and `pr181` records each build at the same time.
- **Older builds log 0 outs in a HUD-loaded game's first event.** Before ProjectRio-Modding e2d0cf6, Boot To Match put the outs on 180 frames after the start, after the stat tracker had logged the first event. Builds with it log the HUD's outs.
- **Waiting takes a frame.** `msb.wait_for_pitch_ready` runs one frame even when the pitcher is ready, which moves the random numbers. To try something from a save state and replay it later, save before the wait, as `play.find_step` and `tas.Lab` do; then the tries match a fresh boot.
- **Load states only for searching.** Loading a state confuses the stat tracker, which doesn't follow it. `play.find_step` searches in a throwaway emulator, and `play.record` replays the found inputs from a fresh boot.
- **Game-ending plays replay.** With 2 outs, the game replays a game-ending strikeout. The replay loads the state saved at the pitch's windup, so the box score drops back for about 300 frames, and the stat tracker waits that out (`g_Stats.replayInd`, 0x8088A81A).
- **Nothing is uploaded.** Games against the CPU are never submitted, and Bullpen's user folder has no tag set.
- **Collect stat files by finishing the game or by quitting** (`menus.quit_to_main_menu`). A quit game's files say who quit (Quitter Team).
