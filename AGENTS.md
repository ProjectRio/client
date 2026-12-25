# Rules for AI agents

This is Project Rio's client, a fork of [Dolphin](https://github.com/dolphin-emu/dolphin). These are
Rio's rules, in place of Dolphin's `AGENTS.md`.

## Leave Dolphin's emulation alone

- Don't change how the emulated console behaves: the CPU, GPU, DSP, disc, memory or timing. Dolphin
  bars AI from this for legal reasons, because a model may have been trained on leaked Nintendo
  material. For Rio, it can also desync netplay and change what the stat tracker records. If a task
  seems to need it, stop and ask the person you're working for.
- Never use or add leaked material, and never commit the game or files extracted from it.
- Don't open pull requests on Dolphin. They only take work from people, who have to understand it and
  say which parts AI wrote. If a change would fix Dolphin itself, tell the person you're working for.

## Keep the next Dolphin merge easy

- Put Rio's code in Rio's own files. In a Dolphin file, leave only a short call, marked with a
  `// Project Rio:` comment.
- List every Dolphin file you change in `Tools/dolphin-files.txt` with the reason. Once you've
  committed, run `python3 Tools/check-dolphin-files.py`.
- To move to a new Dolphin release, follow [docs/merging_dolphin.md](docs/merging_dolphin.md).

## Changes that reach other projects

- **Stat files and HUD files** (`Source/Core/Core/MSB_StatTracker.*`): Rio Web, pyrio and the stream
  overlays read them. Don't add, rename or remove a field without saying which of them it affects.
- **Netplay:** players must be on the same version, and a mistake shows up as a desync in the middle
  of a game. Run the unit tests, and add to `Source/UnitTests/Core/RioNetPlayTest.cpp` when you change
  Rio's messages.
- **Gecko codes** (`Data/Sys/GameSettings/GYQE01.ini`): the source is in
  [ProjectRio-Modding](https://github.com/ProjectRio/ProjectRio-Modding). Change it there too.

## Pull requests

- Work on a branch and open a pull request. `master` only moves when we release.
- Say what you tested and what you didn't.
- Follow the coding style in [Contributing.md](Contributing.md). That file is Dolphin's, so its rules on
  who can contribute are about sending work to Dolphin.
