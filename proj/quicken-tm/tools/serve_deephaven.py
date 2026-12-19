"""Keep the Deephaven server behind the Books app running (127.0.0.1:10001, no Docker).

    pythonw tools/serve_deephaven.py      (started at sign-in by the "Books Deephaven" task; see setup_tasks.ps1)

Runs deephaven/run_server.py with the Pixi env's Python (deephaven/.pixi/envs/default, which also
holds Java 17) and restarts it when it exits or stops answering. "Answering" means a real session
opens (pydeephaven, 60 s timeout), not just an open port: a Deephaven 42.6 server on Windows has
wedged so that it still took connections but opened no new sessions (deephaven-compare
VERIFIED_FACTS C30), and from the phone nobody would be there to restart it. Grace period
5 minutes after a start, then a check every 2 minutes; 3 misses in a row restart it. Backs off when
it crashes repeatedly. If something else already holds :10001 it waits instead of fighting for the
port. Output goes to deephaven/server.log (rotated at 5 MB).
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import applog

ROOT = Path(__file__).resolve().parent.parent
DH = ROOT / "deephaven"
PY = DH / ".pixi" / "envs" / "default" / "python.exe"
LOG = DH / "server.log"
HOST, PORT = "127.0.0.1", 10001
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW
GRACE_S = 300
CHECK_EVERY_S = 120
MISSES_ALLOWED = 3
PROBE = (
    "from pydeephaven import Session\n"
    f"s = Session(host='{HOST}', port={PORT})\n"
    "print(','.join(sorted(t for t in s.tables if t.startswith('web_'))))\n"
    "s.close()\n"
)


def note(msg: str) -> None:
    applog.note(LOG, "supervisor", msg)


def port_taken() -> bool:
    with socket.socket() as s:
        s.settimeout(3)
        return s.connect_ex((HOST, PORT)) == 0


def probe() -> str | None:
    """The web_* tables the server publishes, or None if no session opened within 60 s."""
    try:
        r = subprocess.run([str(PY), "-c", PROBE], capture_output=True, text=True, timeout=60,
                           stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def kill_tree(proc: subprocess.Popen) -> None:
    subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)


def run_once() -> float:
    """Start the server and babysit it until it dies. Returns how long it lived (seconds)."""
    started = time.time()
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    with applog.open_append(LOG) as out:
        proc = subprocess.Popen([str(PY), str(DH / "run_server.py"), "--host", HOST, "--port", str(PORT)],
                                cwd=DH, env=env, stdout=out, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    note(f"started Deephaven (pid {proc.pid})")
    up, misses = False, 0
    while proc.poll() is None:
        time.sleep(15 if not up else CHECK_EVERY_S)
        if proc.poll() is not None:
            break
        if not up and not port_taken():
            if time.time() - started < GRACE_S:
                continue  # still starting
        tables = probe()
        if tables is not None and not up:
            note(f"answering after {time.time() - started:.0f}s; tables: {tables or '(no web_* tables: check app.d errors above)'}")
        up = up or tables is not None
        if not up and time.time() - started < GRACE_S:
            continue
        misses = 0 if tables is not None else misses + 1
        if misses:
            note(f"no session ({misses}/{MISSES_ALLOWED})")
        if misses >= MISSES_ALLOWED:
            note("not answering; restarting")
            kill_tree(proc)
            break
    note(f"Deephaven exited (code {proc.poll()})")
    return time.time() - started


def main() -> None:
    note("supervisor up")
    if not PY.exists():
        note(f"no Pixi env at {PY.parent}; run `pixi install` in {DH}")
        sys.exit(1)
    backoff, waiting = 5, False
    while True:
        if port_taken():  # something else (a server started by hand?) holds :10001
            if not waiting:
                note(f"port {PORT} is already in use; waiting for it to free up")
            waiting = True
            time.sleep(60)
            continue
        waiting = False
        lived = run_once()
        backoff = 5 if lived > 900 else min(backoff * 2, 300)
        note(f"restarting in {backoff}s")
        time.sleep(backoff)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        note(f"supervisor crashed: {e!r}")
        sys.exit(1)
