"""The report of a compare run, made to be attached to a pull request as proof of testing.

compare.py writes four files beside the captures:
  report.json          everything below, as data
  report.md            a summary to paste into the PR: the verdict, where the builds came from,
                       what changed, the coverage line, and the unexpected differences folded up
  report.html          the whole report as one page, its data embedded, no server needed
  bullpen-report.zip   the three, to attach to the PR (GitHub takes a .zip but not .html)

The verdict comes first: no output changes, only intended changes, unexpected changes, or failed
(a game couldn't be played, or no longer makes its play). A run of only some games says so.
The provenance under it says which builds, games and manifest made the result, so a reviewer can
tell it came from the builds under review and rerun the same command.

Nothing in the files names this machine: paths are cut down to the file name or to a path in the
repository, and the captures themselves aren't included, only the differences. The same builds
and games give the same report apart from the date and the run times.
"""

from __future__ import annotations

import getpass
import hashlib
import html
import json
import platform
import re
import subprocess
import tempfile
import time
import zipfile
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import jsondiff

if TYPE_CHECKING:
    from .compare import Finding, GameReport, Options

BULLPEN_DIR = Path(__file__).resolve().parents[1]     # Tools/bullpen
REPO_ROOT = BULLPEN_DIR.parents[1]
FULL_SUITE_BUDGET = 600     # seconds: the whole suite should run in about 10 minutes
FILES = ("report.json", "report.md", "report.html")

VERDICTS = {
    "no output changes": "Every output matches the base build's.",
    "only intended changes": "Every difference is one the manifest intends.",
    "unexpected changes": "Some outputs changed in a way the manifest doesn't intend, or an "
                          "intended change didn't happen.",
    "failed": "A game couldn't be played, no longer makes its play, or wrote broken output.",
}


# ---- Keeping the machine out of it ----

class Scrubber:
    """Cuts this machine's paths and user name out of text."""

    def __init__(self, *extra: tuple[Path, str]):
        places = [(REPO_ROOT, "<repo>"), *extra, (Path(tempfile.gettempdir()), "<temp>"),
                  (Path.home(), "~")]
        self.pairs: list[tuple[str, str]] = []
        for path, name in places:
            try:
                p = str(Path(path).resolve())
            except OSError:
                continue
            for form in {p, p.replace("\\", "/"), p.replace("\\", "\\\\")}:
                self.pairs.append((form, name))
        # Longest first, so a folder inside another is cut as the inner one
        self.pairs.sort(key=lambda kv: -len(kv[0]))
        try:
            user = getpass.getuser()
        except Exception:
            user = ""
        self.user = re.compile(rf"(?i)(?<=[\\/]){re.escape(user)}(?=[\\/])") if len(user) >= 3 else None

    def __call__(self, text: str) -> str:
        for form, name in self.pairs:
            text = re.sub(re.escape(form), lambda _m, n=name: n, text, flags=re.IGNORECASE)
        if self.user:
            text = self.user.sub("<user>", text)
        return text

    def arg(self, a: str) -> str:
        """A command-line argument with its path cut down: a path in the repository relative to
        it, any other path to its file name."""
        label, sep, rest = a.partition("=")
        if sep and not a.startswith("-") and _is_path(rest):
            return f"{label}={self.arg(rest)}"
        if not a.startswith("-") and _is_path(a):
            p = Path(a)
            try:
                return p.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
            except (ValueError, OSError):
                return f".../{p.name}" if p.is_absolute() else self(a.replace("\\", "/"))
        return self(a)


def _is_path(a: str) -> bool:
    # A pattern such as "stat/*:Events/*" is neither absolute nor on disk
    try:
        return Path(a).is_absolute() or (("/" in a or "\\" in a) and Path(a).exists())
    except OSError:
        return False


# ---- Where the result came from ----

_SCM = re.compile(rb"Project Rio \[([^\]\x00]*)\] ([^\x00]+)\x00+([0-9a-f]{40})\x00")


def build_info(binary: Path) -> dict:
    """What a build says about itself: its version string, and the commit and branch it was built
    from (Dolphin's scmrev strings), plus its SHA-256."""
    info: dict[str, Any] = {"file": Path(binary).name}
    try:
        data = Path(binary).read_bytes()
    except OSError as e:
        info["error"] = f"can't read the build: {e.strerror}"
        return info
    info["sha256"] = hashlib.sha256(data).hexdigest()
    info["bytes"] = len(data)
    m = _SCM.search(data)
    if m:
        info["version"] = f"Project Rio [{m[1].decode(errors='replace')}] {m[2].decode(errors='replace')}"
        info["branch"] = m[1].decode(errors="replace")
        info["commit"] = m[3].decode()
        # Whether the tree had uncommitted changes is only in git describe --dirty, which Rio's
        # builds don't keep (their version string takes its place): None when it isn't there
        near = data[max(0, m.start() - 4096):m.end() + 4096]
        info["dirty"] = True if re.search(rb"[\w.]+-\d+-[\w]*-?dirty\x00", near) else None
    else:
        info["version"] = None
        info["note"] = "no version string found in the build"
    return info


def _git(*args: str) -> str | None:
    try:
        out = subprocess.run(["git", *args], cwd=BULLPEN_DIR, capture_output=True, text=True,
                             timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def bullpen_info() -> dict:
    commit = _git("rev-parse", "HEAD")
    if commit is None:
        return {"commit": None, "note": "not a git checkout"}
    status = _git("status", "--porcelain", "--", ".")
    return {"commit": commit, "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
            "dirty": bool(status)}


def games_hash(folders: list[Path]) -> tuple[str, dict[str, str]]:
    """A hash of each game's files, and of the set: the same hash means the same games."""
    each = {}
    for folder in sorted(folders, key=lambda f: f.name):
        h = hashlib.sha256()
        for f in sorted(p for p in Path(folder).rglob("*") if p.is_file()):
            h.update(f.relative_to(folder).as_posix().encode() + b"\0")
            h.update(f.read_bytes().replace(b"\r\n", b"\n") + b"\0")   # same game on any checkout
        each[Path(folder).name] = h.hexdigest()
    whole = hashlib.sha256("".join(f"{k}:{v}\n" for k, v in each.items()).encode()).hexdigest()
    return whole, each


# ---- Building the report ----

def fold(path: str) -> str:
    """A path with its list indices folded to *, so a change in every event is one row."""
    return "/".join("*" if part.isdigit() else part for part in path.split("/"))


def _short(v: Any) -> str:
    return jsondiff._short(v, 80)


def _status(rep: "GameReport") -> str:
    if rep.errors or any(rep.expectations.values()) or any(rep.run_problems.values()):
        return "failed"
    if any(rep.differences.values()):
        return "unexpected"
    if any(rep.allowed.values()):
        return "intended"
    return "match"


def _coverage(out_dir: Path, base_label: str) -> dict:
    try:
        from . import coverage, inventory
        data = coverage.collect(out_dir, base_label)
        _, missing = coverage.report(data)
        items = inventory.load()
    except Exception as e:     # coverage is extra: a broken inventory mustn't lose the report
        return {"error": f"{type(e).__name__}: {e}"}
    reached = data.get("inventory", {}) or {}
    classes = Counter(i.get("class", "?") for i in items)
    targets = [i for i in items if i.get("class") == "target"]
    hit = [i for i in targets if i.get("id") in reached]
    inv_missing = missing.get("inventory", {}) or {}
    return {
        "games_read": len(data.get("games", [])),
        "targets": len(targets), "reached": len(hit),
        "classes": dict(sorted(classes.items())),
        "missing_by_table": {k: v for k, v in sorted(inv_missing.items())},
        "fields_not_reached": {k: v for k, v in sorted(missing.items()) if k != "inventory"},
        "kinds": {k: sorted(set(v)) for k, v in sorted((data.get("kinds") or {}).items())},
    }


def build(reports: dict[str, "GameReport"], labels: list[tuple[str, Path]], opts: "Options", *,
          out_dir: Path, games_dir: Path, games_available: int, only: list[str] | None,
          selection: str | None = None,
          seconds: float, command: list[str], played: bool, coverage: bool = True,
          base_reused: int = 0) -> dict:
    from . import changes
    scrub = Scrubber((Path(out_dir), "<out>"), (Path(games_dir), "<games>"))
    base_label = labels[0][0]
    compared = [lb for lb, _ in labels[1:]]
    manifest = opts.manifest
    intent = opts.intent

    # Every difference, flat
    rows: dict[tuple, dict] = {}
    intended_seen: list[tuple[str, str, str, str]] = []
    totals = Counter()
    per_game: dict[str, dict] = {}
    for name in sorted(reports):
        rep = reports[name]
        status = _status(rep)
        totals[status] += 1
        diffs_out = []
        changed_events: set = set()
        for group, by_label in (("unexpected", rep.differences), ("intended", rep.allowed)):
            for label in sorted(by_label):
                for f in by_label[label]:
                    totals[f"{group} differences"] += 1
                    if group == "intended":
                        intended_seen.append((name, f.stream, f.path, f.kind))
                    changed_events.add(f.event)
                    diffs_out.append({"group": group, "label": label, "stream": f.stream,
                                      "write": f.write, "event": f.event, "path": f.path,
                                      "kind": f.kind, "message": f.message,
                                      "intended_by": f.intended_by})
                    key = (group, f.stream, fold(f.path), f.kind)
                    row = rows.setdefault(key, {
                        "group": group, "stream": f.stream, "path": fold(f.path), "kind": f.kind,
                        "labels": set(), "games": set(), "events": set(), "count": 0,
                        "examples": [], "intended_by": f.intended_by, "_tags": Counter()})
                    row["labels"].add(label)
                    row["games"].add(name)
                    row["count"] += 1
                    ev_key = (name, f.event)
                    if ev_key not in row["events"]:
                        row["events"].add(ev_key)
                        for t in (rep.event_tags.get(f.event, []) if f.event is not None
                                  else ["whole game"]):
                            row["_tags"][t] += 1
                    if len(row["examples"]) < 3 and not any(x["game"] == name for x in row["examples"]):
                        row["examples"].append({
                            "game": name, "label": label, "event": f.event,
                            "summary": rep.event_summary.get(f.event) if f.event is not None else None,
                            "base": _short(f.base) if f.kind in ("changed", "removed", "frame", "writes", "stream") else None,
                            "new": _short(f.new) if f.kind in ("changed", "added", "frame", "writes", "stream") else None,
                            "message": f.message})
        notes = sum(len(v) for v in rep.notes.values())
        totals["formatting notes"] += notes
        per_game[name] = {
            "about": rep.about, "categories": rep.categories, "status": status,
            "seconds": rep.seconds, "writes": rep.writes,
            "errors": rep.errors, "expectations": {k: v for k, v in rep.expectations.items() if v},
            "run_problems": {k: v for k, v in rep.run_problems.items() if v},
            "formatting_notes": notes,
            "events": [{"num": num, "summary": rep.event_summary.get(num, ""),
                        "tags": rep.event_tags.get(num, []), "changed": num in changed_events}
                       for num in sorted(rep.event_tags)],
            "whole_game_changed": None in changed_events,
            "differences": diffs_out,
        }

    fields = []
    for key in sorted(rows, key=lambda k: (k[0] != "unexpected", k[1], k[2], k[3])):
        r = rows[key]
        tags = r.pop("_tags")
        n_events = len(r["events"])
        fields.append({**r, "labels": sorted(r["labels"]), "games": sorted(r["games"]),
                       "events": n_events,
                       "situations": [[t, c] for t, c in sorted(tags.items(), key=lambda tc: (-tc[1], tc[0]))[:6]]})

    missing, skipped = changes.not_seen(intent, intended_seen, set(reports))
    totals["not seen"] = len(missing)

    # The verdict
    partial = None
    if len(reports) < games_available:
        partial = f"partial run: {len(reports)} of {games_available} games" + \
                  (f" ({selection})" if selection else
                   f" (--only {', '.join(sorted(only))})" if only else "")
    if totals["failed"]:
        level = "failed"
    elif totals["unexpected differences"] or missing:
        level = "unexpected changes"
    elif totals["intended differences"]:
        level = "only intended changes"
    else:
        level = "no output changes"
    why = []
    if totals["failed"]:
        why.append(f"{totals['failed']} game(s) failed: " +
                   ", ".join(n for n, g in per_game.items() if g["status"] == "failed"))
    if totals["unexpected differences"]:
        why.append(f"{totals['unexpected differences']} unexpected difference(s) in "
                   f"{totals['unexpected']} game(s), {sum(1 for f in fields if f['group'] == 'unexpected')} field(s)")
    if missing:
        why.append(f"{len(missing)} intended change(s) not seen: " + "; ".join(e.describe() for e in missing))
    if totals["intended differences"]:
        why.append(f"{totals['intended differences']} intended difference(s) in "
                   f"{sum(1 for f in fields if f['group'] == 'intended')} field(s)")
    distinct = {str(b) for _, b in labels}
    kind = "determinism check: one build played " + str(len(labels)) + " times" \
        if len(distinct) == 1 else f"{base_label} against {', '.join(compared)}"

    builds = {}
    for label, binary in labels:
        if label.rsplit(".", 1)[0] in builds and "." in label:
            continue
        builds[label] = build_info(binary)
    gh, each_hash = games_hash([Path(games_dir) / n for n in reports])

    data = {
        "format": 1,
        "verdict": {"level": level, "ok": level in ("no output changes", "only intended changes"),
                    "means": VERDICTS[level], "partial": partial, "why": why, "kind": kind},
        "totals": {
            "games": len(reports), "games_available": games_available,
            "match": totals["match"], "intended": totals["intended"],
            "unexpected": totals["unexpected"], "failed": totals["failed"],
            "unexpected_differences": totals["unexpected differences"],
            "intended_differences": totals["intended differences"],
            "not_seen": len(missing), "formatting_notes": totals["formatting notes"],
        },
        "provenance": {
            "builds": builds,
            "base": base_label, "compared": compared,
            "bullpen": bullpen_info(),
            "games": {"sha256": gh, "each": each_hash, "folder": scrub(str(Path(games_dir).resolve()))},
            "manifest": None if manifest.empty else {"name": manifest.name, "file": manifest.file,
                                                      "sha256": manifest.sha256},
            "allow": list(opts.allow),
            "options": {"strict": opts.strict, "ignore_frames": opts.ignore_frames,
                        "replayed": played, "base_reused": base_reused},
            "command": " ".join(scrub.arg(a) for a in command),
            "date": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "os": f"{platform.system()} {platform.version()} ({platform.machine()})",
            "python": platform.python_version(),
        },
        "manifest": None if manifest.empty else manifest.to_json(),
        "not_seen": [e.describe() for e in missing],
        "not_run": [e.describe() for e in skipped],
        "fields": fields,
        "games": per_game,
        "timing": {
            "seconds": round(seconds, 1),
            "budget_seconds": FULL_SUITE_BUDGET,
            "over_budget": seconds > FULL_SUITE_BUDGET and played,
            "per_game": {n: max(g["seconds"].values(), default=0) for n, g in per_game.items()},
        },
        "coverage": _coverage(Path(out_dir), base_label) if coverage else None,
    }
    # Cut the machine out of every string, and make it plain JSON
    return json.loads(scrub(json.dumps(data, default=_plain)))


def _plain(v):
    if isinstance(v, set):
        return sorted(v, key=str)
    if isinstance(v, Path):
        return v.name
    return str(v)


# ---- Writing it ----

def _pct(a: int, b: int) -> str:
    return f"{100 * a / b:.0f}%" if b else "-"


def _verdict_line(d: dict) -> str:
    v, t = d["verdict"], d["totals"]
    s = f"{t['match']} of {t['games']} games match"
    if t["intended"]:
        s += f", {t['intended']} changed only as intended"
    if t["unexpected"]:
        s += f", {t['unexpected']} changed unexpectedly"
    if t["failed"]:
        s += f", {t['failed']} failed"
    return s


def _build_rows(d: dict) -> list[list[str]]:
    rows = []
    for label, b in d["provenance"]["builds"].items():
        commit = (b.get("commit") or "")[:10] or "?"
        if b.get("dirty"):
            commit += " (dirty)"
        rows.append([label, b.get("version") or b.get("file", "?"), commit, b.get("branch") or "?",
                     (b.get("sha256") or "?")[:16]])
    return rows


def _md_cell(s: Any) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


def markdown(d: dict, html_name: str = "report.html") -> str:
    v, p, t = d["verdict"], d["provenance"], d["totals"]
    out = [f"## Bullpen: {v['level']}", ""]
    out.append(f"**{v['level'].capitalize()}.** {v['means']} {_verdict_line(d)}.")
    if v["partial"]:
        out.append(f"\n> **This is a {v['partial']}**, not the full suite, so it isn't full proof of testing.")
    for line in v["why"]:
        out.append(f"- {line}")
    out += ["", f"Run: {v['kind']}.", ""]
    out += ["| Build | Version | Commit | Branch | SHA-256 |", "|---|---|---|---|---|"]
    out += ["| " + " | ".join(_md_cell(c) for c in r) + " |" for r in _build_rows(d)]
    if any(b.get("dirty") is None for b in p["builds"].values()):
        out += ["", "_A build doesn't record whether its tree had uncommitted changes: build from a commit._"]
    bp = p["bullpen"]
    m = p["manifest"]
    out += ["",
            f"- **Bullpen:** {(bp.get('commit') or '?')[:10]}" + (" (dirty)" if bp.get("dirty") else "")
            + (f" on {bp['branch']}" if bp.get("branch") else ""),
            f"- **Games:** {t['games']} of {t['games_available']}, set `{p['games']['sha256'][:16]}`",
            f"- **Manifest:** " + (f"{m['name']} (`{m['file']}`, `{(m['sha256'] or '')[:12]}`)" if m else "none")
            + (f"; --allow {', '.join(f'`{a}`' for a in p['allow'])}" if p["allow"] else ""),
            f"- **Command:** `{p['command']}`",
            *([f"- **Base build:** {p['options']['base_reused']} games from its earlier runs, with nothing that went "
               "into them changed since"] if p["options"]["base_reused"] else []),
            f"- **When:** {p['date']} on {p['os']}, {d['timing']['seconds']:.0f} s"
            + (" (over the 10-minute budget)" if d["timing"]["over_budget"] else ""),
            ""]
    if d["fields"]:
        out += ["### What changed", "",
                "| Field | Kind | Group | Games | Events | Situations |", "|---|---|---|---|---|---|"]
        for f in d["fields"][:40]:
            sit = ", ".join(f"{tg} ({c})" for tg, c in f["situations"][:4])
            out.append(f"| `{_md_cell(f['stream'] + ':' + (f['path'] or '(top)'))}` | {f['kind']} | "
                       f"{f['group']} | {len(f['games'])} | {f['events']} | {_md_cell(sit)} |")
        if len(d["fields"]) > 40:
            out.append(f"\n...and {len(d['fields']) - 40} more fields in {html_name}.")
        out.append("")
    if d["not_seen"]:
        out += ["### Intended but not seen", ""] + [f"- `{e}`" for e in d["not_seen"]] + [""]
    if d["not_run"]:
        out += ["Not checked (their game wasn't played): " + ", ".join(f"`{e}`" for e in d["not_run"]), ""]
    notes = (d.get("manifest") or {}).get("release_notes") or []
    if notes:
        out += ["### For the release notes (For Stat Tool Developers)", ""] + notes + [""]
    c = d.get("coverage")
    if c and "error" not in c:
        out += [f"**Coverage:** {c['reached']} of {c['targets']} inventory targets reached "
                f"({_pct(c['reached'], c['targets'])}), over {c['games_read']} games.", ""]
    elif c:
        out += [f"**Coverage:** not available ({c['error']}).", ""]
    unexpected = [(n, x) for n, g in d["games"].items() for x in g["differences"] if x["group"] == "unexpected"]
    problems = [(n, g) for n, g in d["games"].items() if g["status"] == "failed"]
    if problems:
        out += ["<details><summary>Failed games</summary>", "", "```"]
        for n, g in problems:
            for label, e in g["errors"].items():
                out.append(f"{n} {label}: couldn't play the game: {e}")
            for label, fs in g["expectations"].items():
                out += [f"{n} {label}: expectation failed: {x}" for x in fs]
            for label, fs in g["run_problems"].items():
                out += [f"{n} {label}: {x}" for x in fs]
        out += ["```", "", "</details>", ""]
    if unexpected:
        out += [f"<details><summary>Unexpected differences ({len(unexpected)})</summary>", "", "```"]
        for n, x in unexpected[:200]:
            ev = f" event {x['event']}" if x["event"] is not None else ""
            at = f" write {x['write']}" if x["write"] is not None else ""
            out.append(f"{n}{ev} [{x['label']}] {x['stream']}{at}: {x['message']}")
        if len(unexpected) > 200:
            out.append(f"... and {len(unexpected) - 200} more in {html_name}")
        out += ["```", "", "</details>", ""]
    out.append("Full report: attach `bullpen-report.zip` (report.html, report.json, report.md).")
    return "\n".join(out) + "\n"


_CSS = """
:root{--bg:#fff;--fg:#1d1d1f;--muted:#5f6368;--line:#e3e3e6;--soft:#f6f6f8;
--ok:#1e7a46;--warn:#9a6200;--bad:#b3261e;--info:#2f5d9e;color-scheme:light dark}
@media (prefers-color-scheme:dark){:root{--bg:#161618;--fg:#ececf0;--muted:#a0a0a8;--line:#33333a;
--soft:#202024;--ok:#5cc58a;--warn:#e0a84a;--bad:#f2867c;--info:#86aef0}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:14px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1100px;margin:0 auto;padding:28px 20px 60px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:32px 0 10px;padding-top:8px;border-top:1px solid var(--line)}
.muted{color:var(--muted)}code,.mono{font:12.5px/1.4 ui-monospace,SFMono-Regular,Consolas,monospace}
.verdict{border:1px solid var(--line);border-left:6px solid var(--c);border-radius:8px;padding:14px 18px;margin:16px 0;background:var(--soft)}
.verdict b{color:var(--c);font-size:18px}
.v-ok{--c:var(--ok)}.v-intended{--c:var(--info)}.v-unexpected{--c:var(--warn)}.v-failed{--c:var(--bad)}
.partial{margin-top:8px;font-weight:600;color:var(--warn)}
table{border-collapse:collapse;width:100%;margin:6px 0 4px}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-weight:600;color:var(--muted);font-size:12.5px}td.n{text-align:right;font-variant-numeric:tabular-nums}
.pill{display:inline-block;padding:0 7px;border-radius:9px;font-size:12px;border:1px solid currentColor;white-space:nowrap}
.s-match,.s-ok{color:var(--ok)}.s-intended{color:var(--info)}.s-unexpected{color:var(--warn)}.s-failed{color:var(--bad)}
.tag{display:inline-block;background:var(--soft);border:1px solid var(--line);border-radius:4px;padding:0 5px;margin:1px 2px 1px 0;font-size:12px}
details{border:1px solid var(--line);border-radius:6px;margin:6px 0;background:var(--bg)}
pre{background:var(--soft);border:1px solid var(--line);border-radius:6px;padding:8px 10px;white-space:pre-wrap}
summary{cursor:pointer;padding:7px 10px}details[open] summary{border-bottom:1px solid var(--line)}
details .in{padding:8px 10px}tr.changed td{background:var(--soft)}
dl{display:grid;grid-template-columns:max-content 1fr;gap:3px 14px;margin:8px 0}dt{color:var(--muted)}dd{margin:0}
"""


def _e(s: Any) -> str:
    return html.escape("" if s is None else str(s))


def _pill(status: str) -> str:
    text = {"match": "match", "intended": "intended only", "unexpected": "unexpected",
            "failed": "failed"}.get(status, status)
    return f'<span class="pill s-{_e(status)}">{_e(text)}</span>'


def to_html(d: dict) -> str:
    v, p, t = d["verdict"], d["provenance"], d["totals"]
    vclass = {"no output changes": "v-ok", "only intended changes": "v-intended",
              "unexpected changes": "v-unexpected", "failed": "v-failed"}[v["level"]]
    h = ['<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">',
         '<meta name="viewport" content="width=device-width,initial-scale=1">',
         f"<title>Bullpen: {_e(v['level'])}</title><style>{_CSS}</style></head><body><main>",
         "<h1>Bullpen stat tracker comparison</h1>",
         f'<div class="muted">{_e(v["kind"])} · {_e(p["date"])}</div>',
         f'<section class="verdict {vclass}" id="verdict"><b>{_e(v["level"].capitalize())}</b>'
         f'<div>{_e(v["means"])} {_e(_verdict_line(d))}.</div>']
    if v["partial"]:
        h.append(f'<div class="partial">This is a {_e(v["partial"])}, not the full suite.</div>')
    if v["why"]:
        h.append("<ul>" + "".join(f"<li>{_e(x)}</li>" for x in v["why"]) + "</ul>")
    h.append("</section>")

    # Summary
    h.append('<h2 id="summary">Summary</h2><table><tr><th>Games</th><th>Match</th><th>Intended only</th>'
             "<th>Unexpected</th><th>Failed</th><th>Unexpected differences</th><th>Intended differences</th>"
             "<th>Intended, not seen</th><th>Run time</th></tr>")
    h.append(f'<tr><td class="n">{t["games"]} of {t["games_available"]}</td><td class="n">{t["match"]}</td>'
             f'<td class="n">{t["intended"]}</td><td class="n">{t["unexpected"]}</td><td class="n">{t["failed"]}</td>'
             f'<td class="n">{t["unexpected_differences"]}</td><td class="n">{t["intended_differences"]}</td>'
             f'<td class="n">{t["not_seen"]}</td><td class="n">{d["timing"]["seconds"]:.0f} s</td></tr></table>')
    if t["formatting_notes"]:
        h.append(f'<p class="muted">{t["formatting_notes"]} write(s) differ only in whitespace or number '
                 "formatting (a failure with --strict).</p>")

    # Provenance
    h.append('<h2 id="provenance">Where this came from</h2><table><tr><th>Build</th><th>Version</th>'
             "<th>Commit</th><th>Branch</th><th>SHA-256</th></tr>")
    for label, b in p["builds"].items():
        commit = _e(b.get("commit") or "?") + (' <span class="pill s-unexpected">dirty</span>' if b.get("dirty") else "")
        h.append(f"<tr><td>{_e(label)}</td><td>{_e(b.get('version') or b.get('file'))}</td>"
                 f'<td class="mono">{commit}</td><td>{_e(b.get("branch") or "?")}</td>'
                 f'<td class="mono">{_e(b.get("sha256") or b.get("error") or "?")}</td></tr>')
    h.append("</table>")
    if any(b.get("dirty") is None for b in p["builds"].values()):
        h.append('<p class="muted">A build doesn\'t record whether its tree had uncommitted changes, '
                 "so build from a commit.</p>")
    bp, m = p["bullpen"], p["manifest"]
    h.append("<dl>")
    h.append(f"<dt>Bullpen</dt><dd class=mono>{_e(bp.get('commit') or bp.get('note'))}"
             f"{' (dirty)' if bp.get('dirty') else ''}{' on ' + _e(bp['branch']) if bp.get('branch') else ''}</dd>")
    h.append(f"<dt>Games</dt><dd>{t['games']} of {t['games_available']}, set "
             f"<span class=mono>{_e(p['games']['sha256'])}</span></dd>")
    h.append("<dt>Manifest</dt><dd>" + (f"{_e(m['name'])} (<code>{_e(m['file'])}</code>, "
                                        f"<span class=mono>{_e(m['sha256'])}</span>)" if m else "none") + "</dd>")
    if p["allow"]:
        h.append("<dt>--allow</dt><dd>" + ", ".join(f"<code>{_e(a)}</code>" for a in p["allow"]) + "</dd>")
    h.append(f"<dt>Command</dt><dd><code>{_e(p['command'])}</code></dd>")
    opts = p["options"]
    h.append(f"<dt>Options</dt><dd>strict {'on' if opts['strict'] else 'off'}, frames "
             f"{'ignored' if opts['ignore_frames'] else 'compared'}, "
             f"{'games played' if opts['replayed'] else 'captures rechecked, nothing played'}, "
             f"{opts['base_reused']} of the base's games from earlier runs</dd>")
    h.append(f"<dt>When</dt><dd>{_e(p['date'])} on {_e(p['os'])}, Python {_e(p['python'])}</dd></dl>")
    if d["manifest"]:
        mf = d["manifest"]
        h.append(f"<p><b>{_e(mf['name'])}</b>: {_e(mf['why'])}</p>")
        if mf["categories"]:
            h.append("<p>Categories: " + "".join(f'<span class="tag">{_e(c)}</span>' for c in mf["categories"]) + "</p>")
        h.append("<table><tr><th>Intended</th><th>Path</th><th>Kinds</th><th>Game</th></tr>")
        for kind, entries in (("change", mf["changes"]), ("must change", mf["must_change"])):
            for e in entries:
                h.append(f"<tr><td>{kind}</td><td><code>{_e(e['path'])}</code></td>"
                         f"<td>{_e(', '.join(e.get('kinds', [])) or 'any')}</td><td>{_e(e.get('game') or 'any')}</td></tr>")
        h.append("</table>")
        if mf.get("release_notes"):
            h.append("<p><b>For the release notes</b> (For Stat Tool Developers), as Markdown:</p>"
                     f"<pre class=mono>{_e(chr(10).join(mf['release_notes']))}</pre>")

    # What changed
    h.append('<h2 id="changed">What changed</h2>')
    if d["not_seen"]:
        h.append('<p class="s-unexpected"><b>Intended but not seen:</b></p><ul>' +
                 "".join(f"<li><code>{_e(e)}</code></li>" for e in d["not_seen"]) + "</ul>")
    if d["not_run"]:
        h.append('<p class="muted">Not checked, because their game wasn\'t played: ' +
                 ", ".join(f"<code>{_e(e)}</code>" for e in d["not_run"]) + "</p>")
    if not d["fields"]:
        h.append('<p class="muted">No output changed.</p>')
    else:
        h.append("<table><tr><th>Field</th><th>Kind</th><th>Group</th><th>Games</th><th>Events</th>"
                 "<th>Situations (events)</th><th>Examples</th></tr>")
        for f in d["fields"]:
            sit = "".join(f'<span class="tag">{_e(tg)} · {c}</span>' for tg, c in f["situations"])
            ex = "<br>".join(
                f"{_e(x['game'])}" + (f" event {x['event']}" if x["event"] is not None else "") +
                (f": <code>{_e(x['base'])}</code> → <code>{_e(x['new'])}</code>"
                 if x["base"] is not None or x["new"] is not None else "")
                for x in f["examples"])
            by = f'<div class="muted">{_e(f["intended_by"])}</div>' if f.get("intended_by") else ""
            h.append(f"<tr><td><code>{_e(f['stream'])}</code><br><code>{_e(f['path'] or '(top)')}</code></td>"
                     f"<td>{_e(f['kind'])}</td><td>{_pill(f['group'])}{by}</td>"
                     f'<td class="n" title="{_e(", ".join(f["games"]))}">{len(f["games"])}</td>'
                     f'<td class="n">{f["events"]}</td><td>{sit}</td><td>{ex}</td></tr>')
        h.append("</table>")

    # By game
    h.append('<h2 id="games">By game</h2>')
    for name, g in d["games"].items():
        n_diff = len(g["differences"])
        secs = ", ".join(f"{k} {s:.0f} s" for k, s in g["seconds"].items() if s)
        h.append(f'<details id="game-{_e(name)}"><summary>{_pill(g["status"])} <b>{_e(name)}</b> '
                 f'<span class="muted">{_e(g["about"])}' + (f" · {n_diff} difference(s)" if n_diff else "") +
                 (f" · {secs}" if secs else "") + '</span></summary><div class="in">')
        if g["categories"]:
            h.append("<p>" + "".join(f'<span class="tag">{_e(c)}</span>' for c in g["categories"]) + "</p>")
        for label, e in g["errors"].items():
            h.append(f'<p class="s-failed">{_e(label)}: couldn\'t play the game: {_e(e)}</p>')
        for label, fs in g["expectations"].items():
            h += [f'<p class="s-failed">{_e(label)}: expectation failed: {_e(x)}</p>' for x in fs]
        for label, fs in g["run_problems"].items():
            h += [f'<p class="s-failed">{_e(label)}: {_e(x)}</p>' for x in fs]
        by_event: dict[Any, list] = {}
        for x in g["differences"]:
            by_event.setdefault(x["event"], []).append(x)
        if g["events"]:
            h.append("<table><tr><th>Event</th><th>What happened</th><th>Situation</th><th>Differences</th></tr>")
            for ev in g["events"]:
                xs = by_event.get(ev["num"], [])
                tags = "".join(f'<span class="tag">{_e(tg)}</span>' for tg in ev["tags"])
                cell = _diff_list(xs) if xs else '<span class="muted">none</span>'
                h.append(f'<tr class="{"changed" if xs else ""}"><td class="n">{ev["num"]}</td>'
                         f"<td>{_e(ev['summary'])}</td><td>{tags}</td><td>{cell}</td></tr>")
            h.append("</table>")
        if None in by_event:
            h.append(f"<p><b>Whole game</b> (not tied to one event):</p>{_diff_list(by_event[None])}")
        h.append("</div></details>")

    # Coverage
    c = d.get("coverage")
    h.append('<h2 id="coverage">Coverage</h2>')
    if not c:
        h.append('<p class="muted">Not measured.</p>')
    elif "error" in c:
        h.append(f'<p class="muted">Not available: {_e(c["error"])}</p>')
    else:
        h.append(f"<p><b>{c['reached']} of {c['targets']}</b> inventory targets reached "
                 f"({_pct(c['reached'], c['targets'])}), over {c['games_read']} games. Items by class: " +
                 ", ".join(f"{_e(k)} {n}" for k, n in c["classes"].items()) + ".</p>")
        if c["missing_by_table"]:
            h.append("<table><tr><th>Not reached</th><th>Count</th><th>Values</th></tr>")
            for table, vals in c["missing_by_table"].items():
                shown = ", ".join(vals[:12]) + (f", and {len(vals) - 12} more" if len(vals) > 12 else "")
                h.append(f'<tr><td><code>{_e(table)}</code></td><td class="n">{len(vals)}</td><td>{_e(shown)}</td></tr>')
            h.append("</table>")
        if c["kinds"]:
            h.append("<p>Kinds of game: " + "; ".join(f"{_e(k)}: {len(v)}" for k, v in c["kinds"].items()
                                                     if not k.startswith("writes ")) + ".</p>")

    h.append('<p class="muted">Made by Tools/bullpen (bullpen.compare). The data behind this page is '
             'embedded below as JSON (<code>#bullpen-report</code>).</p>')
    blob = json.dumps(d, indent=1).replace("</", "<\\/")
    h.append(f'<script type="application/json" id="bullpen-report">{blob}</script>')
    h.append("</main></body></html>")
    return "\n".join(h) + "\n"


def _diff_list(xs: list[dict]) -> str:
    items = []
    for x in xs[:30]:
        at = f" #{x['write']}" if x["write"] is not None else ""
        items.append(f'<div>{_pill(x["group"])} <span class="muted">{_e(x["label"])}</span> '
                     f'<code>{_e(x["stream"])}{_e(at)}</code>: <code>{_e(x["message"])}</code></div>')
    if len(xs) > 30:
        items.append(f'<div class="muted">... and {len(xs) - 30} more (report.json)</div>')
    return "".join(items)


def write(d: dict, out_dir: Path) -> dict[str, Path]:
    out_dir = Path(out_dir)
    texts = {"report.json": json.dumps(d, indent=2) + "\n", "report.md": markdown(d),
             "report.html": to_html(d)}
    paths = {}
    for name, text in texts.items():
        paths[name] = out_dir / name
        paths[name].write_text(text, encoding="utf-8", newline="\n")
    paths["bullpen-report.zip"] = out_dir / "bullpen-report.zip"
    with zipfile.ZipFile(paths["bullpen-report.zip"], "w", zipfile.ZIP_DEFLATED) as z:
        for name in FILES:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))   # same bytes on a rerun
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, texts[name])
    return paths
