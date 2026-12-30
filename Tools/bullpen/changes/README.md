# Change manifests

A manifest lists the changes a piece of stat tracker work means to make to the tracker's output, so a compare run can tell an intended difference from an unexpected one (see [changes.py](../bullpen/changes.py) and the Bullpen README's *Change manifests*). Keep one here per piece of work that changes the output, named for the work, e.g. `fielder-throws.json`, and pass it to compare:

```bash
Tools/bullpen/.venv/bin/python -m bullpen.compare --binary base=<base build> --binary new=<build> --changes fielder-throws --out bullpen-compare
```

`--changes` takes a file, or the name of one in this folder. A refactor that should change nothing needs no manifest.

| Key | What it is |
|---|---|
| `name`, `why` | What the work is and why the output changes. Shown at the top of the report |
| `changes` | The changes it may make: each `{"path": "<output>:<path>", "kinds": [...]}`. A difference matching one is *intended* |
| `must_change` | Changes it must make, each optionally in one `game`. One no difference meets is *intended but not seen*, and fails the run. These are intended too, so they needn't also be in `changes` |
| `categories` | The kinds of game the work is about. With them, compare plays only the games in those categories (and any `must_change` game) unless `--all-games` |
| `release_notes` | Markdown lines for the release notes' *For Stat Tool Developers* section. The report shows them, to copy into the release |

A path is `<output>:<path in it>` with `*` patterns: the outputs are `hud/decoded.hud.json`, `hud/hud.json`, `stat/<file>` (`stat/decoded.*` for the decoded stat file), `web/populate_db`, `web/ongoing_post` and `web/ongoing_update`, and `*` is every one. The path is keys joined with `/`, with `*` for any key or list index: `Events/*/Pitch/Contact/* Fielder/Fielder Action`. An empty path (`hud/*:`) is the whole output, where a reorder of its top-level keys is found.

`kinds` (optional) limits an entry to `changed`, `added`, `removed`, `order` (keys reordered) or `duplicate`, or, for differences outside one output's JSON, `frame`, `writes`, `stream`, `text` or `sequence`.

Compare checks a manifest before playing anything: unknown keys, kinds, a pattern that matches none of the outputs, or a `must_change` game that isn't kept are errors.

- [example.json](example.json): a manifest to copy.
- [planted-test.json](planted-test.json): the manifest for Bullpen's own check, a test build with a planted change (Average Ping + 1, the HUD's port keys swapped). It's how the sorting was checked against a real build.
