"""Check netplay in Auto Golf Mode, between two clients a ping apart.

    python -m bullpen.golf_check [--binary <build>] [--ping 40] [--hold 30]

  double pause  the fielder opens the pause menu, leaves it with A, and it stays closed. Once with the host in
                the field and once with the guest

One client at a time, the golfer, says what the pads were on each frame, and golf changes hands when somebody
pauses and again when they're done. So a pause is where a pad the last golfer remembers can come back.

These run in about real time, and the lag makes each run a little different. Hold START longer (--hold, in
frames) or shorter to look for the edge of a bug.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import msb
from .client import BullpenError, _default_binary
from .hud import boot_hud
from .msb import A
from .netplay import NetPlay

NAMES = ("Bullpen", "Bullpen 2")
# Bugs the client still has, by check. Once one is fixed its check fails until the entry is taken out
KNOWN = {
    "double pause": "The pause menu opens again when the fielder leaves it in Auto Golf Mode: the batter's client "
                    "replays the START it last saw held (NetPlayClient::OnPadData, since ProjectRio 19ba3e5676)",
}


def double_pause(folder: Path, binary: Path, fielder: int, ping: float = 40, hold: int = 30) -> list[int]:
    """How often the menu opened on the host and on the guest, for one pause by the fielder: 0 the host, who is
    player 1, or 1 the guest."""
    hud = boot_hud(folder, innings_selected=9, inning=3, half="top" if fielder else "bottom", outs=0,
                   home_player=NAMES[1])
    with NetPlay(hud=str(hud), log_dir=folder, names=NAMES, binary=binary, golf=True, ping=ping) as net:
        msb.wait_for_pitch_ready(net)
        net.run(frames=90)
        net.pad_script(fielder, [{"frames": 20}, {"frames": hold, "buttons": ["START"]}, {"frames": 230},
                                 {"frames": 5, "buttons": ["A"]}, {"frames": 1}])
        runs = net.both(lambda pen: pen.run(frames=hold + 500, watch=[{"addr": A.IsPaused, "size": 1}]))
    for who in ("host", "guest"):
        log = (folder / who / "emulator_stdout.log").read_text(errors="replace")
        if not all(f"{name} is the golfer" in log for name in NAMES):
            raise BullpenError(f"golf never changed hands, going by the {who}'s log")
    return [sum(1 for e in r.get("trace", []) if e["new"] == 1) for r in runs]


def check_all(binary: Path, folder: Path, ping: float = 40, hold: int = 30) -> dict[str, tuple[list[str], list[str]]]:
    """Each check's problems, and the known bugs it saw."""
    def one(fielder: int) -> list[int] | BullpenError:
        try:
            return double_pause(Path(folder) / ("guest_fields" if fielder else "host_fields"), Path(binary), fielder,
                                ping, hold)
        except BullpenError as err:
            return err
    with ThreadPoolExecutor(2) as pool:
        opened = list(pool.map(one, (0, 1)))
    problems, again = [], {}
    for who, times in zip(("host", "guest"), opened):
        if isinstance(times, BullpenError):
            problems.append(f"with the {who} in the field: {times}")
        elif min(times) == 0 or times[0] != times[1]:
            problems.append(f"with the {who} in the field, the menu opened {times[0]} times on the host and {times[1]} "
                            "on the guest")
        elif times[0] > 1:
            again[who] = f"with the {who} in the field, the menu opened {times[0]} times for one pause"
    known = KNOWN.get("double pause")
    if known and not problems:
        # It comes and goes with the guest in the field, so only the host's turn says it's gone
        if "host" not in again:
            problems.append("the menu stayed closed: if the bug is fixed, take it out of golf_check.KNOWN")
        return {"double pause": (problems, [known] if again else [])}
    return {"double pause": ([*problems, *again.values()], [])}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bullpen.golf_check", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--binary", type=Path, default=_default_binary())
    ap.add_argument("--ping", type=float, default=40, help="milliseconds there and back")
    ap.add_argument("--hold", type=int, default=30, help="frames START is held for")
    a = ap.parse_args(argv)
    failed = False
    with tempfile.TemporaryDirectory(prefix="bullpen-golf-") as tmp:
        for name, (problems, known) in check_all(a.binary, Path(tmp), a.ping, a.hold).items():
            failed = failed or bool(problems)
            print(f"{'FAIL' if problems else 'PASS'}  {name}")
            print("".join([f"      {p}\n" for p in problems] + [f"      known bug: {k}\n" for k in known]), end="")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
