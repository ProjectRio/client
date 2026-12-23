# Staying on mainline Dolphin

Project Rio is a fork of [Dolphin](https://github.com/dolphin-emu/dolphin). We follow its releases,
which come out about every three months with small fixes in between (2609, 2609a, 2609b).

`Tools/dolphin-base.txt` says which release we are on.

## Adding a Rio feature

Every Dolphin file we edit can conflict with the next Dolphin release, so keep Rio's code in Rio's
own files and leave only a short call in Dolphin's, marked with a `// Project Rio:` comment.

Each Dolphin file we change is listed in `Tools/dolphin-files.txt` with the reason, and CI fails when
one isn't, or when a listed file no longer differs. Files we add don't need listing. To check before
pushing:

```bash
python3 Tools/check-dolphin-files.py
```

If a change fixes Dolphin rather than adding to Rio, offer it to Dolphin too. Once they have it, we
no longer have to carry it.

## Merging a Dolphin release

Merge the release's tag, not Dolphin's `master`. Don't rebase, and don't copy files over: the merge
records which Dolphin commits we have, and the next merge depends on it.

1. Fetch Dolphin's tags and merge on a new branch:

   ```bash
   git fetch https://github.com/dolphin-emu/dolphin.git refs/tags/2612:refs/tags/dolphin-2612
   ```

   ```bash
   git merge dolphin-2612
   ```

2. Settle the conflicts by starting from Dolphin's side and putting Rio's change back on top.
3. Put the new tag and its commit in `Tools/dolphin-base.txt`, then run the check above.
4. Update the submodules: `git submodule update --init --recursive`.
5. Compare the stat tracker's output with the last release's, using Bullpen's kept games.
6. Play a netplay match between two platforms before releasing. Everyone has to update together:
   netplay only accepts players on the same version.

Every Monday the *Dolphin upstream* workflow tries the merge with Dolphin's `master` and builds the
result. When it fails, its summary lists the conflicts, so there's time to deal with them before the
next release.
