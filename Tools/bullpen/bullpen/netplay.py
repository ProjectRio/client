"""Two emulators playing each other over the client's own netplay, driven as one game.

    with NetPlay(hud="hud.json", log_dir=...) as net:
        play.play_plan(net, plan)      # anything that takes a Bullpen
        net.host.stats(), net.guest.stats()

Every call goes to both emulators at once: they run the same number of frames, so a memory write lands
on the same frame of each and the two games stay alike. A pad belongs to the port it has in the game,
whichever emulator owns it: the host is player 1, the guest player 2. Reads come from the host.

Calls to only one of them are how to test what netplay does when the games part: write something to
net.guest alone and the client notices the desync.
"""

from __future__ import annotations

import shutil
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
                 user_dir: Path | None = None, paused: bool = True, **pen_args):
        port = _free_port()
        self.pens: list[Bullpen] = []
        for who, name in zip(("host", "guest"), names):
            sub = {key: Path(folder) / who for key, folder in
                   (("log_dir", log_dir), ("capture", capture), ("user_dir", user_dir)) if folder}
            # The host hands its HUD to the guest, as it does for a Fast Reset. Both start paused, on
            # the same frame
            self.pens.append(Bullpen(hud=hud, no_replays=no_replays, paused=True, input_delay=INPUT_DELAY, **sub, **pen_args, extra_args=[
                f"--bullpen-netplay-{'host' if who == 'host' else 'join'}", str(port),
                "--bullpen-netplay-name", name]))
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

    def __enter__(self) -> "NetPlay":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.close()
