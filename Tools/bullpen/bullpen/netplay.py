"""Two emulators playing each other over the client's own netplay, driven as one game.

    with NetPlay(hud="hud.json", log_dir=...) as net:
        play.play_plan(net, plan)      # anything that takes a Bullpen
        net.host.stats(), net.guest.stats()

Every call goes to both emulators at once: they run the same number of frames, so a memory write lands
on the same frame of each and the two games stay alike. A pad belongs to the port it has in the game,
whichever emulator owns it: the host is player 1, the guest player 2. Reads come from the host.

NetPlay(golf=True) plays in Auto Golf Mode, the client's default, and ping= puts the guest that many
milliseconds away. The golfer's pads then reach the game at once and the other player's about a ping late,
so a run isn't the same frame for frame each time. The golfer changes as it does online: the batter, the
fielder once the ball is in play, and whoever paused. The emulators' logs say who it is.

Calls to only one of them are how to test what netplay does when the games part: write something to
net.guest alone and the client notices the desync.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .client import Bullpen, BullpenError, _free_port

# The two emulators answer the same way to everything but these
_HOST_ONLY = ("read", "read_bytes", "status", "stats", "screenshot")
# Rio's netplay buffers at least 8 polls of the pads, two a frame
INPUT_DELAY = 4


class NetPlay:
    def __init__(self, hud: str | None = None, log_dir: Path | None = None, no_replays: bool = True,
                 names: tuple[str, str] = ("Bullpen", "Bullpen 2"), capture: Path | None = None,
                 user_dir: Path | None = None, paused: bool = True, golf: bool = False, ping: float = 0,
                 jitter: float = 0, quick_match: Path | None = None, **pen_args):
        """ping: milliseconds there and back between the two; jitter: up to this many more each way, at random.
        quick_match: a file for the lobby's Quick Match (quick_match.quick_args writes one). The host turns it on
        with the file's settings, and each player sends their own roster and readies up."""
        port = _free_port()
        self.golf, self.ping, self.jitter = golf, ping, jitter
        # The guest joins through lag.py, when there's any
        self._ports = (port, _free_port() if ping or jitter else port)
        self._lag: subprocess.Popen | None = None
        self.pens: list[Bullpen] = []
        for who, name, at in zip(("host", "guest"), names, self._ports):
            sub = {key: Path(folder) / who for key, folder in
                   (("log_dir", log_dir), ("capture", capture), ("user_dir", user_dir)) if folder}
            # The host hands its HUD to the guest, as it does for a Fast Reset. Both start paused, on
            # the same frame
            self.pens.append(Bullpen(hud=hud, no_replays=no_replays, paused=True, input_delay=0 if golf else INPUT_DELAY, **sub, **pen_args, extra_args=[
                f"--bullpen-netplay-{'host' if who == 'host' else 'join'}", str(at),
                "--bullpen-netplay-name", name, *(["--bullpen-netplay-golf"] if golf and who == "host" else []),
                *(["--bullpen-quick-match", str(Path(quick_match).resolve())] if quick_match else [])]))
        self.host, self.guest = self.pens
        self.paused = paused
        self._pool = ThreadPoolExecutor(2)

    def both(self, do) -> list:
        """Run do(pen) on both emulators at once."""
        return list(self._pool.map(do, self.pens))

    def start(self) -> "NetPlay":
        for pen in self.pens:
            if pen.user_dir is None:
                pen.own_user_dir("bullpen-net-")
            if pen.hud:     # where the client looks for the game to resume
                folder = Path(pen.user_dir) / "HudFiles"
                folder.mkdir(parents=True, exist_ok=True)
                shutil.copy(pen.hud, folder / "hud.json")
        def start(pen: Bullpen) -> None:
            if pen is self.guest:   # whoever joins first is the host
                deadline = time.time() + 30
                log = Path(self.host.log_dir or self.host.user_dir) / "emulator_stdout.log"
                while not (log.exists() and "Netplay: hosting" in log.read_text(errors="replace")):
                    if time.time() > deadline:
                        raise BullpenError("the host never opened its lobby:\n" + self.host.stderr_tail())
                    time.sleep(0.02)
            pen.start(timeout=70)
        try:
            if self._ports[0] != self._ports[1]:
                self._lag = subprocess.Popen([sys.executable, "-m", "bullpen.lag", *map(str, reversed(self._ports)),
                                              str(self.ping / 2), str(self.jitter)], stdin=subprocess.PIPE)
            self.both(start)
        except Exception:
            self.close()
            raise
        return self

    def call(self, cmd: str, **params) -> dict:
        if cmd in _HOST_ONLY:
            return self.host.call(cmd, **params)
        return self.both(lambda pen: pen.call(cmd, **params))[0]

    def __getattr__(self, name: str):
        value = getattr(self.host, name)
        if not callable(value) or name.startswith("_") or name in _HOST_ONLY:
            return value

        def on_both(*args, **kwargs):
            return self.both(lambda pen: getattr(pen, name)(*args, **kwargs))[0]
        return on_both

    def close(self) -> None:
        if self._pool is not None:
            self.both(lambda pen: pen.close())
            self._pool.shutdown()
            self._pool = None
        if self._lag is not None:
            self._lag.communicate()     # it stops when its input ends
            self._lag = None

    def __enter__(self) -> "NetPlay":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.close()
