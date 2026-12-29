"""A Rio Web server for one test, on this machine: its own Postgres in a temporary folder, the code of a
local ProjectRio-web checkout, two players, a community and a game mode.

    with LocalRioWeb() as web:
        with Bullpen(hud=..., rio_web=web.url, rio_keys=web.keys, tag_set=web.tag_set) as pen:
            ...                          # the client uploads what it plays to web
        web.process()                    # put the uploads in the database
        with web.pyrio() as rio:
            rio.games(...)

It needs Postgres's programs (initdb and postgres) and a checkout with its Python environment in venv/,
both only read. The database is a new one that listens on 127.0.0.1 alone and goes with the folder when
the test ends; a Postgres already running on the machine isn't touched, and nothing reaches the live site.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from .client import REPO, BullpenError

SERVER = Path(__file__).resolve().parent / "rio_web_server.py"
CHECKOUT = Path(os.environ.get("BULLPEN_RIO_WEB", REPO.parent / "ProjectRio-web"))


def _postgres_bin() -> Path:
    found = shutil.which("initdb")
    places = ([Path(found).parent] if found else []) + \
        sorted(Path("/opt/homebrew/opt").glob("postgresql@*/bin")) + \
        sorted(Path("/usr/lib/postgresql").glob("*/bin"))
    for place in places:
        if (place / "initdb").exists() and (place / "postgres").exists():
            return place
    raise BullpenError("a local Rio Web needs Postgres's initdb and postgres, and they weren't found")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LocalRioWeb:
    def __init__(self, checkout: str | Path = CHECKOUT, *, python: str | Path | None = None,
                 ref: str | None = os.environ.get("BULLPEN_RIO_WEB_REF"),
                 gecko_codes: list[tuple[str, str, str]] = (), timeout: float = 60):
        """ref: run this commit or branch of the checkout rather than its files as they are now.
        gecko_codes: (name, description, code) of codes the game mode brings, as Rio Web's "Gecko
        Code" tags do."""
        self.checkout = Path(checkout)
        self.ref = ref
        self.python = Path(python or self.checkout / "venv" / "bin" / "python")
        self.gecko_codes = list(gecko_codes)
        self.timeout = timeout
        self.dir: Path | None = None
        self._database = self._server = None

    @staticmethod
    def missing() -> str | None:
        """What this machine lacks to run one, or None."""
        if not (CHECKOUT / "app").is_dir():
            return f"no ProjectRio-web checkout at {CHECKOUT} (set BULLPEN_RIO_WEB)"
        if not (CHECKOUT / "venv" / "bin" / "python").exists():
            return f"no Python environment in {CHECKOUT / 'venv'}"
        if importlib.util.find_spec("httpx") is None:
            return "pyrio's web client isn't installed: pip install -e '.[web]'"
        try:
            _postgres_bin()
        except BullpenError as e:
            return str(e)
        return None

    def __enter__(self) -> "LocalRioWeb":
        if not self.python.exists():
            raise BullpenError(f"Rio Web's Python isn't at {self.python}")
        self.dir = Path(tempfile.mkdtemp(prefix="bullpen-web-"))
        try:
            self._start()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def _start(self) -> None:
        programs, data = _postgres_bin(), self.dir / "pg"
        subprocess.run([programs / "initdb", "-D", data, "-U", "bullpen", "--auth=trust", "-E", "UTF8", "--no-sync",
                        "--locale=C"], check=True, capture_output=True)
        port = self.database_port = _free_port()
        # No fsync: the database is thrown away
        self._database = subprocess.Popen(
            [programs / "postgres", "-D", data, "-p", str(port), "-c", "listen_addresses=127.0.0.1",
             "-c", "unix_socket_directories=", "-c", "fsync=off", "-c", "synchronous_commit=off",
             "-c", "full_page_writes=off"],
            stdout=(self.dir / "postgres.log").open("wb"), stderr=subprocess.STDOUT)
        self._wait_port(port, self._database, "postgres.log")

        self.port = _free_port()
        # Only what's named here: the checkout's settings are for the deployed site
        env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "TMPDIR") if k in os.environ}
        env |= {"POSTGRES_URL": f"127.0.0.1:{port}", "POSTGRES_USER": "bullpen", "POSTGRES_PW": "none",
                "POSTGRES_DB": "postgres", "RIO_ENV": "development", "FLASK_SKIP_DOTENV": "1",
                "SECRET_KEY": secrets.token_hex(16), "JWT_SECRET_KEY": secrets.token_hex(16),
                "PYTHONDONTWRITEBYTECODE": "1", "BULLPEN_GECKO_CODES": json.dumps(self.gecko_codes)}
        code = self.checkout
        if self.ref:
            code = self.dir / "code"
            code.mkdir()
            tar = subprocess.run(["git", "-C", self.checkout, "archive", self.ref], check=True, capture_output=True)
            subprocess.run(["tar", "-x", "-C", code], input=tar.stdout, check=True)
        work = self.dir / "web"
        work.mkdir()
        log = self.dir / "web.log"
        self._server = subprocess.Popen([self.python, SERVER, code, str(self.port), work],
                                        stdout=log.open("wb"), stderr=subprocess.STDOUT, env=env, cwd=work)
        self._wait_port(self.port, self._server, "web.log")
        line = next(l for l in log.read_text(errors="replace").splitlines() if l.startswith("RIO WEB READY "))
        self.seeded = json.loads(line.removeprefix("RIO WEB READY "))

    def _wait_port(self, port: int, process: subprocess.Popen, log: str) -> None:
        end = time.time() + self.timeout
        while time.time() < end:
            if process.poll() is not None:
                break
            with socket.socket() as s:
                s.settimeout(1)
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    return
            time.sleep(0.05)
        tail = (self.dir / log).read_text(errors="replace")[-1500:]
        raise BullpenError(f"the local {log.removesuffix('.log')} server didn't start:\n{tail}")

    def close(self) -> None:
        for process, stop in ((self._server, signal.SIGTERM), (self._database, signal.SIGINT)):
            if process is not None and process.poll() is None:
                process.send_signal(stop)
                try:
                    process.wait(10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        if self.dir is not None:
            shutil.rmtree(self.dir, ignore_errors=True)
            self.dir = None

    # ---- What the test needs from it ----

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def tag_set(self) -> int:
        return self.seeded["tag_set"]

    @property
    def keys(self) -> list[str]:
        """The two players' Rio Keys, player 1's first."""
        return [p["rio_key"] for p in self.seeded["players"]]

    def post(self, path: str, body: dict | str, *, admin: bool = False) -> tuple[int, str]:
        headers = {"Content-Type": "application/json"}
        if admin:
            headers["Authorization"] = f"ApiKey {self.seeded['admin_api_key']}"
        data = (body if isinstance(body, str) else json.dumps(body)).encode()
        request = urllib.request.Request(self.url + path, data, headers)
        try:
            with urllib.request.urlopen(request, timeout=60) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(errors="replace")

    def process(self) -> list[str]:
        """Put the uploads in the database. Returns the ones Rio Web refused, with what it logged."""
        status, text = self.post("/populate_db/process/", {}, admin=True)
        if status != 200:
            raise BullpenError(f"Rio Web didn't process the uploads: {status} {text[:300]}")
        refused = sorted(p.name for p in (self.dir / "web" / "uploads").glob("defect_*"))
        return [f"{name}: {self._reason(name)}" for name in refused]

    def _reason(self, name: str) -> str:
        log = self.dir / "web" / "endpoint_log.log"
        lines = log.read_text(errors="replace").splitlines() if log.exists() else []
        wanted = f"game upload {name.removeprefix('defect_')} could not be ingested: "
        return next((l.split(wanted)[1] for l in lines if wanted in l), "no reason logged")

    def query(self, sql: str) -> list[list[str]]:
        """Rows straight from the database, as text, for what the site stores but pyrio doesn't read."""
        done = subprocess.run([_postgres_bin() / "psql", "-h", "127.0.0.1", "-p", str(self.database_port),
                               "-U", "bullpen", "-d", "postgres", "-AtF", "\t", "-c", sql],
                              capture_output=True, text=True, check=True)
        return [line.split("\t") for line in done.stdout.splitlines()]

    def digest(self) -> str:
        """Of the code it's running, so a test knows if the site has changed since it passed."""
        code = self.dir / "code" if self.ref else self.checkout
        h = hashlib.sha256(SERVER.read_bytes())
        for path in sorted((code / "app").rglob("*.py")):
            h.update(path.relative_to(code).as_posix().encode() + b"\0" + path.read_bytes())
        return h.hexdigest()

    def pyrio(self):
        """pyrio's client, pointed at this server."""
        from pyrio.web import RioClient
        return RioClient(base_url=self.url, api_key=self.seeded["admin_api_key"])
