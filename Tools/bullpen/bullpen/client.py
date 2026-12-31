"""Talks to a running Bullpen emulator (dolphin-emu-nogui --bullpen-port N) and launches one.

The wire protocol is newline-delimited JSON over 127.0.0.1, one request and one reply at a time.
See Source/Core/Core/Bullpen.cpp for every command.
"""

from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]  # ProjectRio checkout
WORKSPACE = REPO.parent  # the Rio workspace, if this checkout lives in one


class BullpenError(RuntimeError):
    pass


class BadStatFile(BullpenError):
    """The tracker wrote something that can't be read."""


def _tracker_regions() -> list[tuple[int, int]]:
    from .tracker_memory import regions   # it imports this module
    return regions()


def _default_binary() -> Path:
    env = os.environ.get("BULLPEN_BINARY")
    if env:
        return Path(env)
    if sys.platform == "win32":
        # The Visual Studio build (Source/dolphin-emu.sln) puts every binary in Binary/x64
        return REPO / "Binary" / "x64" / "DolphinNoGUI.exe"
    for build in ("build-bullpen", "build"):
        p = REPO / build / "Binaries" / "dolphin-emu-nogui"
        if p.exists():
            return p
    return REPO / "build-bullpen" / "Binaries" / "dolphin-emu-nogui"


def _default_iso() -> Path:
    env = os.environ.get("BULLPEN_ISO")
    if env:
        return Path(env)
    # The game folder can hold other games' images too
    isos = sorted((WORKSPACE / "game").glob("*.iso"))
    for p in isos:
        if "superstar baseball" in p.name.lower():
            return p
    return WORKSPACE / "game" / "Mario Superstar Baseball (USA).iso"


# Settings for a reproducible, unattended emulator. Single core and a fixed clock keep runs
# deterministic, so the same HUD and inputs replay the same game; speed 0
# runs as fast as the host allows; ports 1 and 2 hold standard controllers Bullpen drives.
_DOLPHIN_INI = """[Core]
CPUThread = False
EmulationSpeed = 0.0
SIDevice0 = 6
SIDevice1 = 6
SIDevice2 = 0
SIDevice3 = 0
AudioStretch = False
EnableCustomRTC = True
CustomRTCValue = 0x5F5E1000
[DSP]
Backend = No Audio Output
[Interface]
ConfirmStop = False
PauseOnFocusLost = False
UsePanicHandlers = False
[Analytics]
Enabled = False
PermissionAsked = True
"""


def _ensure_sys_dir(binary: Path) -> None:
    """On macOS a bare executable looks for Sys at <exe dir>/Contents/Resources/Sys."""
    if sys.platform != "darwin":
        return
    sys_link = binary.parent / "Contents" / "Resources" / "Sys"
    if sys_link.exists():
        return
    sys_link.parent.mkdir(parents=True, exist_ok=True)
    target = REPO / "Data" / "Sys"
    try:
        sys_link.symlink_to(target)
    except FileExistsError:   # another worker, starting the same binary, made it first
        pass


# The system can offer a port again before the emulator given it has opened it, so remember the latest
_ports_given: deque[int] = deque(maxlen=500)
_ports_lock = threading.Lock()


def _free_port() -> int:
    with _ports_lock:
        while True:
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
            if port not in _ports_given:
                _ports_given.append(port)
                return port


@dataclass
class Bullpen:
    """One emulator process with Bullpen on. Use as a context manager, or call close()."""

    hud: str | None = None
    paused: bool = False
    # Turn on the client's Disable Replays option
    no_replays: bool = False
    binary: Path = field(default_factory=_default_binary)
    iso: Path = field(default_factory=_default_iso)
    user_dir: Path | None = None
    port: int = 0
    log_dir: Path | None = None
    # "Null" runs fastest but draws nothing; "Metal" (macOS) or "OGL" can take screenshots
    video: str = "Null"
    # Do the work of drawing the game even with nothing to show it on. Without it runs are about three
    # times as fast. The game's luck depends on its timing, so compare only runs with the same setting
    draw: bool = False
    # A text file of Gecko codes in Dolphin's format ("$Name [Author]", then its lines), all turned on
    codes: Path | None = None
    # A folder for a copy of every stat file, HUD and Rio Web payload the tracker writes, in
    # order (see capture.py). The emulator makes it.
    capture: Path | None = None
    # Seconds to wait for any one reply. A long run is ~10 s at Null video speed, so a reply this
    # late means the emulator is stuck (e.g. on an alert), not busy
    reply_timeout: float = 300
    # A Rio Web server on this machine to send games to, e.g. "http://127.0.0.1:5000". Without it
    # the emulator sends nothing anywhere
    rio_web: str | None = None
    rio_keys: list[str] | None = None   # players 1 and 2's keys on that server
    tag_set: int | None = None          # and the id of the game mode to play, from that server
    # Frames between a pad being set and the game reading it, beyond the usual
    input_delay: int = 0
    # How many controllers are plugged in. The game's menus act on the ones that are, so leave it at the
    # usual two unless a test needs controller 3 or 4
    controllers: int = 2
    # More command line options, e.g. netplay.py's
    extra_args: list[str] = field(default_factory=list)

    proc: subprocess.Popen | None = None
    _sock: socket.socket | None = None
    _file = None
    _next_id: int = 0
    _own_user_dir: bool = False
    _own_port: bool = False
    # The stat files there were at each snapshot, so a restore can drop the later ones
    _snapshot_files: dict[str, set[str]] = field(default_factory=dict)

    def start(self, timeout: float = 30.0) -> "Bullpen":
        if not self.binary.exists():
            raise BullpenError(f"no Bullpen build at {self.binary}; build the dolphin-nogui target "
                           "(see Tools/bullpen/README.md) or set BULLPEN_BINARY")
        if not self.iso.exists():
            raise BullpenError(f"no game at {self.iso}; set BULLPEN_ISO")
        _ensure_sys_dir(self.binary)
        if self.user_dir is None:
            self.own_user_dir("bullpen-user-")
        self.user_dir = Path(self.user_dir)
        (self.user_dir / "Config").mkdir(parents=True, exist_ok=True)
        (self.user_dir / "Config" / "Dolphin.ini").write_text(
            re.sub(r"(SIDevice(\d) = )\d", lambda m: m[1] + ("6" if int(m[2]) < self.controllers else "0"), _DOLPHIN_INI))
        if self.codes:
            text = Path(self.codes).read_text(encoding="utf-8").strip()
            names = [re.sub(r"\s*\[[^\]]*\]\s*$", "", line) for line in text.splitlines() if line.startswith("$")]
            settings = self.user_dir / "GameSettings"
            settings.mkdir(exist_ok=True)
            (settings / "GYQE01.ini").write_text("\n".join(["[Gecko]", text, "[Gecko_Enabled]", *names, ""]),
                                                 encoding="utf-8")
        self.log_dir = Path(self.log_dir or self.user_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._own_port = self._own_port or not self.port

        args = [str(self.binary), "-p", "headless", "-u", str(self.user_dir), "-v", self.video,
                "-e", str(self.iso)]
        if self.hud:
            args += ["--bullpen-hud", str(self.hud)]
        if self.paused:
            args += ["--bullpen-paused"]
        if self.no_replays:
            args += ["--bullpen-no-replays"]
        if self.draw:
            args += ["--bullpen-draw"]
        if self.capture:
            args += ["--bullpen-capture", str(Path(self.capture).resolve())]
        if self.rio_web:
            args += ["--bullpen-rio-web", self.rio_web]
        if self.rio_keys:
            args += ["--bullpen-rio-keys", ",".join(self.rio_keys)]
        if self.tag_set:
            args += ["--bullpen-tag-set", str(self.tag_set)]
        args += self.extra_args
        self.stdout_path = self.log_dir / "emulator_stdout.log"
        self.stderr_path = self.log_dir / "emulator_stderr.log"
        self._launch(args)
        tries = 5   # another program can take the port before the emulator opens it
        deadline = time.time() + timeout
        while True:
            if self.proc.poll() is not None:
                if self._own_port and tries > 1 and "can't listen on" in self.stderr_tail():
                    tries -= 1
                    self._launch(args)
                    continue
                raise BullpenError("the emulator exited during startup:\n" + self.stderr_tail())
            try:
                # Not before this emulator has the port, or the one that answers could be another
                if "BULLPEN READY" not in self.stderr_tail(10000):
                    raise ConnectionError
                self._sock = socket.create_connection(("127.0.0.1", self.port), timeout=1)
                break
            except OSError:
                if time.time() > deadline:
                    self.close()
                    raise BullpenError("the emulator never opened its Bullpen port")
                time.sleep(0.05)
        self._sock.settimeout(self.reply_timeout)
        self._file = self._sock.makefile("rw", encoding="utf-8")
        # A paused start stops once the first frame has run
        while not (st := self.call("status")).get("started") or self.paused and (st["state"] != "paused" or not st["frame"]):
            if time.time() > deadline:
                raise BullpenError("the game never started")
            time.sleep(0.05)
        return self

    def _launch(self, args: list[str]) -> None:
        if self._own_port:
            self.port = _free_port()
        self.proc = subprocess.Popen([*args, "--bullpen-port", str(self.port)], stdout=open(self.stdout_path, "w"),
                                     stderr=open(self.stderr_path, "w"),
                                     stdin=subprocess.DEVNULL)

    def stderr_tail(self, lines: int = 30) -> str:
        try:
            return "\n".join(Path(self.stderr_path).read_text(errors="replace").splitlines()[-lines:])
        except OSError:
            return ""

    def stdout_tail(self, lines: int = 60) -> str:
        try:
            return "\n".join(Path(self.stdout_path).read_text(errors="replace").splitlines()[-lines:])
        except OSError:
            return ""

    def call(self, cmd: str, **params) -> dict:
        if self._file is None:
            raise BullpenError("not connected")
        self._next_id += 1
        params = {k: v for k, v in params.items() if v is not None}
        self._file.write(json.dumps({"id": self._next_id, "cmd": cmd, **params}) + "\n")
        self._file.flush()
        try:
            line = self._file.readline()
        except TimeoutError:
            raise BullpenError(f"{cmd}: no reply in {self.reply_timeout:.0f} s, so the emulator is "
                               "stuck:\n" + self.stdout_tail(15)) from None
        if not line:
            raise BullpenError("the emulator closed the connection:\n" + self.stderr_tail())
        reply = json.loads(line)
        if not reply.get("ok"):
            raise BullpenError(f"{cmd}: {reply.get('error')}")
        reply.pop("ok", None)
        reply.pop("id", None)
        return reply

    # Thin wrappers over the protocol

    def status(self) -> dict:
        return self.call("status")

    def pause(self) -> dict:
        return self.call("pause")

    def run(self, frames: int | None = None, until: list[dict] | None = None, mode: str = "any",
            watch: list[dict] | None = None, timeout: float | None = None) -> dict:
        return self.call("run", frames=frames, until=until, mode=mode, watch=watch, timeout=timeout)

    def _memory(self, cmd: str, addr: int, **params) -> dict:
        """A memory command, retried at the physical address if the CPU stopped with address
        translation off (in an interrupt handler, say), when 0x80000000-0x817FFFFF isn't mapped."""
        try:
            return self.call(cmd, addr=addr, **params)
        except BullpenError as err:
            if "is not a RAM address" not in str(err) or not 0x80000000 <= addr < 0x81800000:
                raise
            return self.call(cmd, addr=addr - 0x80000000, **params)

    def step(self, frames: int = 1, *, pads: dict[int, dict | None] | None = None,
             read: list[tuple[int, int]] | None = None, every: int = 0, until: list[dict] | None = None,
             mode: str = "any", timeout: float = 300.0) -> dict:
        """Act, run and look, in one round trip.

        pads: what each controller holds from here on, by port, as pad() takes it ({"buttons": ["A"],
        "stick": [255, 128]}), or None to let go; a port left out keeps what it had. read: stretches of
        memory, [(address, length), ...]. The reply's "data" is their bytes, end to end, on the last
        frame; with every=n, "samples" has them as they were on each nth frame."""
        r = self.call("run", frames=frames, until=until, mode=mode, timeout=timeout, every=every or None,
                      pads={str(p): v for p, v in pads.items()} if pads else None,
                      read=[{"addr": a, "len": n} for a, n in read] if read else None)
        if "data" in r:
            r["data"] = bytes.fromhex(r["data"])
        if "samples" in r:
            r["samples"] = [bytes.fromhex(s) for s in r["samples"]]
        return r

    def read(self, addr: int, size: int = 1, type: str | None = None, count: int | None = None):
        r = self._memory("read", addr, size=size, type=type, count=count)
        return r["values"] if "values" in r else r["value"]

    def read_bytes(self, addr: int, length: int) -> bytes:
        """Raw memory, big-endian as the GameCube holds it; up to 1 MiB."""
        return bytes.fromhex(self._memory("read_bytes", addr, len=length)["hex"])

    def write(self, addr: int, value, size: int = 1, type: str | None = None):
        return self._memory("write", addr, value=value, size=size, type=type)["value"]

    def write_code(self, addr: int, instruction: int) -> int:
        """Change an instruction of the game's code."""
        return self._memory("write", addr, value=instruction, size=4, code=True)["value"]

    def pad(self, port: int = 0, buttons: list[str] | None = None, stick=None, cstick=None):
        return self.call("pad", port=port, buttons=buttons or [], stick=stick, cstick=cstick)

    def pad_script(self, port: int, steps: list[dict], append: bool = False) -> dict:
        return self.call("pad_script", port=port, steps=steps, append=append)

    def press(self, port: int, buttons: list[str], frames: int = 3, stick=None, release: int = 2):
        """Press and release: hold for `frames`, then neutral for `release` frames."""
        steps = [{"frames": frames, "buttons": buttons, "stick": stick}]
        if release:
            steps.append({"frames": release})
        return self.pad_script(port, steps)

    def pad_clear(self, port: int | None = None):
        return self.call("pad_clear", port=port)

    def save_state(self, path) -> dict:
        return self.call("save_state", path=str(path))

    def load_state(self, path) -> dict:
        return self.call("load_state", path=str(path))

    def snapshot(self, name: str = "start") -> dict:
        """Keep the whole game as it is now in the emulator's memory, stat tracker included."""
        self._snapshot_files[name] = {p.name for p in self.stat_files_dir.glob("*.json")}
        return self.call("snapshot", name=name)

    def restore(self, name: str = "start") -> dict:
        """Go back to a snapshot, as if the frames since had never run. Clears the pads, and deletes
        the stat files written since, which would otherwise look like the next run's."""
        reply = self.call("restore", name=name)
        for path in self.stat_files_dir.glob("*.json"):
            if path.name not in self._snapshot_files.get(name, set()):
                path.unlink()
        return reply

    def drop_snapshot(self, name: str = "start") -> dict:
        return self.call("drop_snapshot", name=name)

    def movie(self) -> dict:
        """Everything done to the game so far: the pads held on each frame, and the writes and resets.
        It follows snapshots, so after restore() it's what led to the game as it is now. movie.py plays
        it back."""
        return self.call("movie")

    def play_pads(self, runs: list) -> None:
        """Script all four pads from here on: [[frames, pads in hex], ...], as movie() gives them."""
        self.call("play_pads", pads=runs)

    def reset(self) -> dict:
        """Press the console's reset button. The game reboots over the next second or so of frames."""
        return self.call("reset")

    def stats(self, decoded: bool = True) -> dict:
        """The stat file as it would be if the game ended now: finished events only."""
        text = self.call("stats", decoded=decoded)["json"]
        try:
            return json.loads(text)
        except ValueError as e:
            line = text.splitlines()[getattr(e, "lineno", 1) - 1].strip()
            raise BadStatFile(f"the stat file isn't valid JSON: {line}") from None

    def start_capture(self, folder: Path | None) -> dict:
        """Capture into this folder from here on, or stop with None."""
        return self.call("capture", dir=str(Path(folder).resolve()) if folder else "")

    def start_recording(self, path: Path) -> dict:
        """Record what the stat tracker reads, every frame from here on, for replay.py. The tracker
        has to be recorded from its start, so do this before the game begins."""
        return self.call("record", path=str(Path(path).resolve()),
                         regions=[list(r) for r in _tracker_regions()])

    def stop_recording(self) -> int:
        """Finish the recording; returns its frames."""
        return self.call("record")["frames"]

    def screenshot(self, path, max_frames: int = 10) -> Path:
        """Save the next frame as a PNG. Advances the game a frame or two."""
        path = Path(path).resolve()
        self.call("screenshot", path=str(path))
        for _ in range(max_frames):
            self.run(frames=1)
            for _ in range(50):
                if path.exists() and path.stat().st_size > 0:
                    return path
                time.sleep(0.01)
        raise BullpenError("no screenshot was saved; start the Bullpen with video='Metal' or 'OGL'")

    @property
    def stat_files_dir(self) -> Path:
        return Path(self.user_dir) / "StatFiles" / "MarioSuperstarBaseball"

    def close(self) -> None:
        if self._file is not None:
            try:
                self.call("stop")
            except Exception:
                pass
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None
        self._file = None
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.proc = None
        if self._own_user_dir:   # nearly all of it, and there can be thousands of these in a run
            shutil.rmtree(Path(self.user_dir) / "GC", ignore_errors=True)

    def own_user_dir(self, prefix: str) -> None:
        """Make a throwaway user folder. It goes when Python exits, so a game's stat file can still be
        read once the emulator has closed."""
        self.user_dir = Path(tempfile.mkdtemp(prefix=prefix))
        self._own_user_dir = True
        atexit.register(shutil.rmtree, self.user_dir, ignore_errors=True)

    def __enter__(self) -> "Bullpen":
        return self.start() if self.proc is None else self

    def __exit__(self, *exc) -> None:
        self.close()
