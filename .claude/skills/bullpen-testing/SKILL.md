---
name: bullpen-testing
description: Tests Project Rio client changes by playing real games with Bullpen, the headless client driven from Python, and says which checks fit which change and what their results prove. Use when testing, verifying or reproducing anything in the client that a game can show, such as a stat tracker, stat file, hud.json, Fast Reset, Quick Match, CPU, netplay or Gecko code change; when comparing two builds; when fixing a stat file bug; when adding or repairing a kept game; or when a PR needs a Bullpen report.
---

# Testing changes with Bullpen

Bullpen boots the client with no window, plays scripted games and checks what the stat tracker writes. [Tools/bullpen/README.md](../../../Tools/bullpen/README.md) is the reference for building, installing and every command. This skill covers choosing checks and reading results.

A change is tested when a check that could have caught the mistake ran on a build of that exact commit, and anything Bullpen can't see is named.

## Choose the checks

Commands are `python -m bullpen.<name>` with Bullpen's Python environment. `--help` on each explains its cases.

| What changed | Run |
|---|---|
| Stat tracker, while editing | `test --quick`: unit tests and the tracker over recorded games, in seconds |
| Stat tracker, before a PR | `test`, then `compare` between the PR's target and the change |
| Fast Reset, the HUD loader or Boot To Match | `boot_check`, and `compare` |
| Quick Match or saved rosters | `quick_match`: the same teams drafted on the game's menus must start the same match |
| CPU levels or CPU vs. CPU | `cpu_check` |
| Teams with no captain | `captain_check` |
| Netplay or Auto Golf Mode | `golf_check`, and the kept `netplay_*` games |
| A Gecko code | A game with that code on (`Bullpen(codes=...)`) that shows its effect, then `compare` if every game gets the code |
| Bullpen's own code | `test --all`, and any check above that uses the changed module |

`boot_check`, `quick_match`, `cpu_check` and `captain_check` aren't part of `test`, so a pass there says nothing about them.

## Fix a stat file bug

1. **Check real games first**, if this machine has a local copy of Rio Web's data (the rio-data skill). Group the bad values by what could explain them, such as swing type, batting hand, CPU or client version. That can show the cause, or that there's no bug, in minutes. Only read the copy, and keep players' names out of commits, tests and reports.
2. **See it fail.** Find or make a kept game that shows the bug on the build without the fix. A game that never failed can't show that the fix works. Games named `wrong_*` already show known bugs, and `coverage` lists what no game reaches yet.
3. **Say what should change.** Write a manifest in `Tools/bullpen/changes/`. Put the corrected field under `must_change` for that game, so a fix that does nothing fails too. Keep `changes` narrow: a pattern like `*:*` would hide a side effect.
4. **Fix it, build, and compare** with the build from step 2, over every kept game.
5. **Take the bug's `known` entry out** of each `game.json` that has it. The tests fail until you do, and from then on the game guards the fix.

For step 2, `lab` is the quickest way to find the play: it plays short variations on one or more builds in seconds and judges each.

To add a game, write a `Scenario` in `scenarios.py` and `make` it. Set the play up with both controllers (`at_bat` steps) where you can, since a play against the CPU has to be searched for. For a rare bug, `test --random` finds cases and `shrink` turns one into a small kept game.

Decide what the right value is from the game itself: its own at-bat log and line score (which `answer_key.py` reads), its memory, or the mssb-dtk decompilation. The old build's output only shows what changed, not what's right.

## Several fixes at once

For a batch of fixes that ship together, give each its own branch and run the full checks once, on all of them merged:

- **Each branch:** `test --quick`, and `compare --only <game>` for the games that show the bug and others like the plays it touches. Say in its summary that the full suite is still to come (`--not-tested`).
- **Before finishing a branch:** `git merge-tree --write-tree <branch> <other branch>` shows conflicts with the others in seconds.
- **The merged build:** the full `test`, `compare --all-games` with a manifest that joins the branches' own, and `test --random 5`. Fixes can affect each other, so look at every unexpected difference. A batch isn't tested until this passes.

A fix that gets its own PR still needs the full checks.

## Builds

- Both builds in a `compare` need Bullpen's code. For a release that doesn't have it, build that release with Bullpen merged in.
- On Windows, use two names and no others, both in `Binary/x64` next to `Sys`: `DolphinNoGUI.exe` for the change and `DolphinNoGUI-base.exe` for the build it's compared with. Windows Firewall stops and asks the user about every new name. The report names each build's commit, so check there that they're the right two.
- `compare` uses the base's earlier runs again while nothing behind them has changed. `--fresh-base` plays them all, if a result looks stale.
- `test` rebuilds only a ninja build folder. For a Visual Studio build it tests the existing program, so build first or you'll be testing the old code.
- A change only to Bullpen's Python needs no new client build.

## When something fails

Find out which of these it is before changing anything:

- **The change broke it:** it passes on the base build and fails on the new one.
- **It was already broken:** it fails on both. Report it separately.
- **The test is wrong:** the check assumed something the game doesn't do. Show what the game does before changing an expectation, and don't loosen one just to get a pass.
- **A one-off:** the emulator didn't start or timed out. Rerun that case, and mention the first failure in your report.

`--accept` and `--allow` declare that a difference is right. Use them only for one you can explain.

Some results mislead:

- **Bullpen can hide a bug.** `msb.wait_for_game_start` works around a Boot To Match bug that left runners on base every half inning. To test the client as players get it, check whether a helper writes to the game's memory.
- **Player and side differ.** Some of the game's arrays go by player 1 and 2, others by away and home. Test with player 1 at home as well as away.
- **Luck depends on timing.** An extra frame before a pitch, or drawing the game, changes the random numbers. Compare builds with the same settings and inputs.
- **Save states don't take the tracker back.** Use `pen.snapshot` and `pen.restore` in a run whose stat file you'll check.

## Limits

- **What Bullpen can't see:** the desktop app's windows, real controllers, netplay between two computers, and platforms you didn't run on. Say which of these the change touches, so a person can test them.
- **Game files stay local.** Never commit or attach the disc image, save states, memory dumps or `recordings/`: they hold the game's data. GitHub's CI has no disc, so games are played on someone's machine.
- **Uploads go to a local Rio Web only.** Bullpen refuses other addresses. Don't work around that, because test games would land in real players' stats.
- **Shared machines:** other agents may be running emulators. Stop only the ones you started, by process id, and lower `--workers` or `--jobs` when running checks side by side.

## Report the results

End with a summary to paste into the PR, made by `summary` so its counts and versions come from the runs and the build:

```bash
python -m bullpen.boot_check --binary <build> > boot.log 2>&1; echo "exit $?" >> boot.log
python -m bullpen.summary --binary <build> --check "Fast Reset=boot.log" --compare <compare's --out> \
    --target <the branch the PR goes into> --why "games/mercy=<reason>" --not-tested "the desktop app"
```

Repeat `--check`, `--why` and `--not-tested` as needed. The `exit` line shows that a check finished; without it the check isn't counted as a pass. In PowerShell the code is `$LASTEXITCODE`. Make the summary with the same Python environment as the checks, since it reports that environment's pyrio. Run every check on the same build, and include the ones that failed.

**Report every changed test.** The summary lists each test added, changed or removed since the target branch. Give a `--why` for each changed or removed one: what the game does that made the old test wrong, or which fix it now guards. Tell the user about them in your reply too, even when everything passes, because a pass means less if the test was changed to get it. Include tests that you skipped, narrowed or allowed a difference in.

List failures that were there before the change separately from new ones. For a stat tracker PR, also attach `compare`'s `bullpen-report.zip`, which has the details behind its row in the table.
