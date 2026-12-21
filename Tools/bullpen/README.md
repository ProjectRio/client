# Bullpen

Bullpen runs the Project Rio client headless and lets a script or an agent control it. It can:
- boot straight into any game situation, using a HUD file and the Fast Reset boot code
- run the game a set number of frames, or until memory conditions hold
- read and write memory
- press buttons on any controller
- take screenshots and save states
- read the stat files the client's tracker writes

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
| `hud.py` | Makes scenario HUDs: `make_hud` plays a game up to the situation with [pyrio](https://github.com/ProjectRio/pyrio)'s `pyrio.synthetic`; `boot_hud` writes just the situation |
| `statfile.py` | Reads and summarizes stat files |
| `symbols.py` | Looks up mssb-dtk symbols and gives their address in the running game |
| `mcp_server.py` | The MCP server: one emulator kept between calls, for agents |
| `pr181.py` | Tests for ProjectRio PR #181's stat tracker fixes, on any number of builds |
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
- `bullpen_screenshot`, `bullpen_save_state` and `bullpen_load_state`
- `bullpen_finish_game` and `bullpen_stat_file`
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
1. boots a HUD in the top of the last inning with the CPU home team ahead, so the play ends the game or leads to its end
2. finds inputs for the play in a throwaway emulator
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
- **A HUD-loaded game's first event logs 0 outs.** The out count reaches memory only when the first pitch starts.
- **Load states only for searching.** Loading a state confuses the stat tracker, which doesn't follow it. `play.find_step` searches in a throwaway emulator, and `play.record` replays the found inputs from a fresh boot.
- **Game-ending plays replay.** With 2 outs, the game replays a game-ending strikeout. The replay loads the state saved at the pitch's windup, so the box score drops back for about 300 frames, and the stat tracker waits that out (`g_Stats.replayInd`, 0x8088A81A).
- **Nothing is uploaded.** Games against the CPU are never submitted, and Bullpen's user folder has no tag set.
- **The pause menu's Return to Main Menu can't be selected** in these games. Collect stat files by finishing the game.
