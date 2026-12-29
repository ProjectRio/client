"""Tests of the change manifests and the report's sorting, on made-up outputs: no emulator needed.

    Tools/bullpen/.venv/bin/python -m unittest discover Tools/bullpen/tests
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from unittest import mock

from bullpen import capture, changes, compare, games, report
from bullpen.client import BullpenError

HUD = "hud/decoded.hud.json"


def hud(event: str, **values) -> str:
    doc = {"Event Num": event, "Away Port": 1, "Home Port": 0, "Inning": 1, "Outs": 0}
    doc.update(values)
    return json.dumps(doc, indent=2)


def stat(ping: int = 0, n_events: int = 2, extra: dict | None = None) -> str:
    events = []
    for i in range(n_events):
        ev = {"Event Num": i, "Inning": 1, "Half Inning": 0, "Outs": i, "Result of AB": "None",
              "Runner Batter": {"Runner Initial Base": 0, "Steal": "None", "Out Type": "None"},
              "Pitch": {"Pitch Type": "Curve", "Type of Swing": "None", "Star Pitch": 0}}
        ev.update((extra or {}).get(i, {}))
        events.append(ev)
    return json.dumps({"GameID": "abc", "Away Player": "Bullpen", "Home Player": "CPU",
                       "Average Ping": ping, "Events": events}, indent=2)


def writes(*items: tuple[str, str, str, int]) -> list[capture.Write]:
    """(group, name, text, frame) in order."""
    return [capture.Write(i + 1, frame, group, name, text) for i, (group, name, text, frame) in enumerate(items)]


STAT_NAME = "decoded.20260101T000000_Bullpen-Vs-CPU_abc.json"


def game(ping=0, ports=(1, 0), hud_extra=None, stat_extra=None, swap=False):
    def h(e):
        d = {"Event Num": e, "Away Port": ports[0], "Home Port": ports[1]}
        if swap:
            d = {"Event Num": e, "Home Port": ports[1], "Away Port": ports[0]}
        d.update(hud_extra or {})
        return json.dumps(d)
    return writes(("hud", "decoded.hud.json", h("0a"), 10), ("hud", "decoded.hud.json", h("0b"), 20),
                  ("web", "ongoing_update", json.dumps({"Outs": 0}), 20),
                  ("hud", "decoded.hud.json", h("1a"), 30), ("hud", "decoded.hud.json", h("1b"), 40),
                  ("stat", STAT_NAME, stat(ping, extra=stat_extra), 50))


def manifest(**data) -> changes.Manifest:
    return changes.parse(data, "test.json")


class ManifestChecks(unittest.TestCase):
    def test_unknown_key(self):
        with self.assertRaisesRegex(BullpenError, "unknown key"):
            changes.parse({"changes": ["*:X"], "chnages": []})

    def test_unknown_entry_key(self):
        with self.assertRaisesRegex(BullpenError, r"changes\[0\]: unknown key"):
            changes.parse({"changes": [{"path": "*:X", "kind": ["changed"]}]})

    def test_bad_kind(self):
        with self.assertRaisesRegex(BullpenError, "unknown kind"):
            changes.parse({"changes": [{"path": "*:X", "kinds": ["edited"]}]})

    def test_no_colon(self):
        with self.assertRaisesRegex(BullpenError, "no ':'"):
            changes.parse({"changes": ["Average Ping"]})

    def test_output_that_matches_nothing(self):
        with self.assertRaisesRegex(BullpenError, "matches none of the tracker's outputs"):
            changes.parse({"changes": ["stats/*:Average Ping"]})

    def test_unclosed_bracket(self):
        with self.assertRaisesRegex(BullpenError, "unclosed"):
            changes.parse({"changes": ["*:Runner [12B"]})

    def test_game_only_in_must_change(self):
        with self.assertRaisesRegex(BullpenError, "only for must_change"):
            changes.parse({"changes": [{"path": "*:X", "game": "single"}]})

    def test_empty(self):
        with self.assertRaisesRegex(BullpenError, "no changes"):
            changes.parse({"name": "nothing"})

    def test_release_notes_and_categories(self):
        m = manifest(changes=["*:X"], categories="fielding", release_notes=["- one", "- two"])
        self.assertEqual(m.categories, ["fielding"])
        self.assertEqual(m.release_notes, ["- one", "- two"])
        with self.assertRaisesRegex(BullpenError, "list of strings"):
            changes.parse({"changes": ["*:X"], "release_notes": [1]})

    def test_missing_game(self):
        m = manifest(must_change=[{"game": "nope", "path": "*:X"}])
        self.assertTrue(changes.check_games(m, {"single"}))
        self.assertFalse(changes.check_games(m, {"nope"}))

    def test_kept_manifests_load(self):
        for f in sorted(changes.CHANGES_DIR.glob("*.json")):
            with self.subTest(f.name):
                changes.load(f)

    def test_load_by_name(self):
        self.assertEqual(changes.load(Path("planted-test")).file, "planted-test.json")


class Categories(unittest.TestCase):
    def test_games_for(self):
        cats = {"single": ["at-bat"], "steal": ["baserunning"], "pick": ["baserunning", "at-bat"]}
        m = manifest(changes=["*:X"], categories=["baserunning"])
        self.assertEqual(changes.games_for(m, cats), ["pick", "steal"])
        m = manifest(changes=["*:X"], categories=["baserunning"], must_change=[{"game": "single", "path": "*:X"}])
        self.assertEqual(changes.games_for(m, cats), ["pick", "steal", "single"])

    def test_no_categories_yet(self):
        m = manifest(changes=["*:X"], categories=["baserunning"])
        self.assertIsNone(changes.games_for(m, {"single": [], "steal": []}))
        self.assertIsNone(changes.games_for(manifest(changes=["*:X"]), {"single": ["at-bat"]}))


class Sorting(unittest.TestCase):
    def compare(self, new, m: changes.Manifest | None = None, allow=(), base=None):
        opts = compare.Options(allow=list(allow), manifest=m or changes.Manifest())
        return compare.compare_writes(base or game(), new, opts, "single")

    def test_no_change(self):
        d, a, n = self.compare(game())
        self.assertEqual((d, a, n), ([], [], []))

    def test_unexpected_without_manifest(self):
        d, a, _ = self.compare(game(ping=1))
        self.assertEqual([(f.path, f.kind, f.base, f.new) for f in d], [("Average Ping", "changed", 0, 1)])
        self.assertEqual(a, [])

    def test_intended_by_manifest(self):
        d, a, _ = self.compare(game(ping=1), manifest(changes=[{"path": "*:Average Ping", "kinds": ["changed"]}]))
        self.assertEqual(d, [])
        self.assertEqual([f.path for f in a], ["Average Ping"])
        self.assertIn("Average Ping", a[0].intended_by)

    def test_kind_limits_an_entry(self):
        d, a, _ = self.compare(game(ping=1), manifest(changes=[{"path": "*:Average Ping", "kinds": ["added"]}]))
        self.assertEqual([f.path for f in d], ["Average Ping"])
        self.assertEqual(a, [])

    def test_allow_is_intended(self):
        d, a, _ = self.compare(game(ping=1), allow=["stat/*:Average Ping"])
        self.assertEqual(d, [])
        self.assertEqual(a[0].intended_by, "--allow stat/*:Average Ping")

    def test_key_order_in_every_hud_write(self):
        d, a, _ = self.compare(game(swap=True), manifest(changes=[{"path": "hud/*:", "kinds": ["order"]}]))
        self.assertEqual(d, [])
        self.assertEqual([(f.stream, f.write, f.kind, f.event) for f in a],
                         [(HUD, i, "order", e) for i, e in enumerate([0, 0, 1, 1])])

    def test_must_change_is_intended_and_seen(self):
        m = manifest(must_change=[{"game": "single", "path": "stat/decoded.*:Average Ping"}])
        d, a, _ = self.compare(game(ping=1), m)
        self.assertEqual(d, [])
        missing, skipped = changes.not_seen(m, [("single", f.stream, f.path, f.kind) for f in a], {"single"})
        self.assertEqual((missing, skipped), ([], []))

    def test_must_change_in_another_game_is_unexpected(self):
        m = manifest(must_change=[{"game": "walk", "path": "stat/decoded.*:Average Ping"}])
        d, a, _ = self.compare(game(ping=1), m)
        self.assertEqual([f.path for f in d], ["Average Ping"])

    def test_not_seen(self):
        m = manifest(changes=["*:Average Ping"],
                     must_change=[{"game": "single", "path": "stat/decoded.*:Events/*/Pitch/Spin", "kinds": ["added"]}])
        d, a, _ = self.compare(game(ping=1), m)
        missing, _ = changes.not_seen(m, [("single", f.stream, f.path, f.kind) for f in a], {"single"})
        self.assertEqual([e.path for e in missing], ["stat/decoded.*:Events/*/Pitch/Spin"])

    def test_not_run(self):
        m = manifest(must_change=[{"game": "walk", "path": "*:X"}])
        missing, skipped = changes.not_seen(m, [], {"single"})
        self.assertEqual(missing, [])
        self.assertEqual([e.game for e in skipped], ["walk"])

    def test_frames_and_counts(self):
        new = game()
        new[0].frame = 11
        d, _, _ = self.compare(new)
        self.assertEqual([(f.path, f.kind) for f in d], [("(frame)", "frame")])
        d, a, _ = self.compare(new, manifest(changes=[{"path": "hud/*:(frame)", "kinds": ["frame"]}]))
        self.assertEqual((len(d), len(a)), (0, 1))
        d, _, _ = self.compare(game()[:-1])
        self.assertEqual([(f.stream.split("/")[0], f.kind) for f in d], [("stat", "stream")])

    def test_events(self):
        new = game(stat_extra={1: {"RBI": 1}}, hud_extra={"Outs": 2})
        d, _, _ = self.compare(new)
        ev = {(f.stream.split("/")[0], f.path): f.event for f in d}
        self.assertEqual(ev[("stat", "Events/1/RBI")], 1)
        self.assertEqual(sorted(f.event for f in d if f.stream == HUD), [0, 0, 1, 1])

    def test_web_payload_takes_the_hud_beside_it(self):
        base = game()
        new = game()
        new[2].text = json.dumps({"Outs": 1})
        d, _, _ = self.compare(new, base=base)
        self.assertEqual([(f.stream, f.event) for f in d], [("web/ongoing_update", 0)])


class NothingWritten(unittest.TestCase):
    """A game may write nothing only if that's what it's kept to show."""
    NOTHING = [{"stream": HUD, "writes": 0}, {"stream": "web/populate_db", "writes": 0}]

    def compare(self, expect: list, base: list, new: list) -> compare.GameReport:
        kept = games.Game("mode_practice", "practice", [], expect=expect, categories=["game-flow"])
        wrote = {"base": base, "new": new}
        with (tempfile.TemporaryDirectory() as tmp,
              mock.patch.object(games.Run, "writes", lambda run: wrote[run.label])):
            return compare.run_game(kept, [("base", Path(tmp)), ("new", Path(tmp))], Path(tmp), compare.Options(),
                                    play=False)

    def test_passes_when_the_game_expects_nothing(self):
        self.assertTrue(self.compare(self.NOTHING, [], []).ok)

    def test_fails_when_the_game_expects_output(self):
        for expect in ([], [{"event": {"Inning": 1}}], [{"stream": HUD, "writes": 1}]):
            rep = self.compare(expect, [], [])
            self.assertEqual(rep.errors, dict.fromkeys(("base", "new"), "nothing was captured"), expect)

    def test_fails_when_one_build_starts_writing(self):
        self.assertFalse(self.compare(self.NOTHING, [], game()).ok)
        only_stat = writes(("stat", STAT_NAME, stat(), 50))     # nothing the expectations name
        rep = self.compare(self.NOTHING, [], only_stat)
        self.assertEqual([f.kind for f in rep.differences["new"]], ["stream"])


class Verdicts(unittest.TestCase):
    def run_report(self, new, m=None, allow=()):
        opts = compare.Options(allow=list(allow), manifest=m or changes.Manifest())
        rep = compare.GameReport("single", "a single")
        locate, rep.event_tags, rep.event_summary = compare.situations.for_run(game())
        d, a, n = compare.compare_writes(game(), new, opts, "single", locate)
        rep.differences["new"], rep.allowed["new"], rep.notes["new"] = d, a, n
        with tempfile.TemporaryDirectory() as tmp:
            data = report.build({"single": rep}, [("base", Path(tmp) / "a.exe"), ("new", Path(tmp) / "b.exe")],
                                opts, out_dir=Path(tmp), games_dir=Path(tmp), games_available=1, only=None,
                                seconds=1.0, command=["python", "-m", "bullpen.compare", "--out", tmp],
                                played=True, coverage=False)
            paths = report.write(data, Path(tmp))
            texts = {k: p.read_text(encoding="utf-8") for k, p in paths.items() if k != "bullpen-report.zip"}
        return data, texts

    def test_no_output_changes(self):
        data, _ = self.run_report(game())
        self.assertEqual(data["verdict"]["level"], "no output changes")
        self.assertTrue(data["verdict"]["ok"])

    def test_unexpected(self):
        data, texts = self.run_report(game(ping=1, swap=True))
        self.assertEqual(data["verdict"]["level"], "unexpected changes")
        fields = {(f["path"], f["kind"], f["group"]) for f in data["fields"]}
        self.assertIn(("Average Ping", "changed", "unexpected"), fields)
        self.assertIn(("", "order", "unexpected"), fields)
        self.assertIn("Average Ping", texts["report.md"])

    def test_only_intended(self):
        m = changes.load(changes.CHANGES_DIR / "planted-test.json")
        data, texts = self.run_report(game(ping=1, swap=True), m)
        self.assertEqual(data["verdict"]["level"], "only intended changes")
        self.assertTrue(data["verdict"]["ok"])
        self.assertIn("Planted test change", texts["report.html"])

    def test_intended_but_not_seen_fails(self):
        m = manifest(changes=["*:Average Ping", {"path": "hud/*:", "kinds": ["order"]}],
                     must_change=[{"game": "single", "path": "stat/decoded.*:Events/*/Pitch/Spin"}],
                     release_notes=["- Spin is recorded."])
        data, texts = self.run_report(game(ping=1, swap=True), m)
        self.assertEqual(data["verdict"]["level"], "unexpected changes")
        self.assertFalse(data["verdict"]["ok"])
        self.assertEqual(data["not_seen"], ["stat/decoded.*:Events/*/Pitch/Spin in single"])
        self.assertIn("- Spin is recorded.", texts["report.md"])

    def test_situations_in_rows(self):
        data, _ = self.run_report(game(stat_extra={1: {"RBI": 1}}))
        row = next(f for f in data["fields"] if f["path"] == "Events/*/RBI")
        self.assertIn(["1 out", 1], row["situations"])

    def test_no_machine_paths(self):
        _, texts = self.run_report(game(ping=1))
        tmp = tempfile.gettempdir()
        for name, text in texts.items():
            self.assertNotIn(tmp, text, name)
            self.assertNotIn(tmp.replace("\\", "/"), text, name)
            self.assertNotIn(str(Path.home()), text, name)


if __name__ == "__main__":
    unittest.main()
