"""Keep the Books web app (web/, Vite on 127.0.0.1:4011) running.

    pythonw tools/serve_web.py        (started at sign-in by the "Books Web" task; see setup_tasks.ps1)

Builds the app (`vite build`) and serves the build with `vite preview`: no on-the-fly compiling,
so it answers at once even on a busy PC, and the phone loads one bundle instead of hundreds of
modules. If the build fails it falls back to the dev server. The server is restarted when it
exits, or when it stops answering after a startup grace period (5 failed checks a minute apart,
20 s each). Backs off when it crashes repeatedly. If something else is already serving :4011
(e.g. a dev server you started by hand) it waits instead of fighting for the port.
Output goes to web/server.log (rotated at 5 MB). After editing web/src, restart the "Books Web"
task (or kill the vite process) to rebuild.
"""
from __future__ import annotations

import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import applog

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
LOG = WEB / "server.log"
URL = "http://127.0.0.1:4011/"
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW
GRACE_S = 600  # a cold start on a busy PC has taken almost 2 minutes; don't judge before this
CHECK_EVERY_S = 60
MISSES_ALLOWED = 5


def note(msg: str) -> None:
    applog.note(LOG, "supervisor", msg)


def healthy(timeout: float = 20) -> bool:
    try:
        with urllib.request.urlopen(URL, timeout=timeout) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def kill_tree(proc: subprocess.Popen) -> None:
    subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)


def build() -> bool:
    """Production build into web/dist. False (fall back to dev) if it fails."""
    with applog.open_append(LOG) as out:
        r = subprocess.run(["npm.cmd", "run", "build"], cwd=WEB, stdout=out, stderr=subprocess.STDOUT,
                           stdin=subprocess.DEVNULL, creationflags=NO_WINDOW, timeout=900)
    note(f"build exit {r.returncode}")
    return r.returncode == 0


def run_once() -> float:
    """Start the server and babysit it until it dies. Returns how long it lived (seconds)."""
    started = time.time()
    script = "preview" if build() else "dev"
    with applog.open_append(LOG) as out:
        proc = subprocess.Popen(["npm.cmd", "run", script], cwd=WEB, stdout=out, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        note(f"started vite {script} (pid {proc.pid})")
        up, misses = False, 0
        while proc.poll() is None:
            time.sleep(CHECK_EVERY_S)
            if proc.poll() is not None:
                break
            ok = healthy()
            if ok and not up:
                note(f"answering after {time.time() - started:.0f}s")
            up = up or ok
            if not up and time.time() - started < GRACE_S:
                continue  # still starting
            misses = 0 if ok else misses + 1
            if misses >= MISSES_ALLOWED:
                note(f"not answering for {MISSES_ALLOWED} checks; restarting")
                kill_tree(proc)
                break
        note(f"vite exited (code {proc.poll()})")
    return time.time() - started


def main() -> None:
    note("supervisor up")
    backoff = 5
    while True:
        if healthy(timeout=5):  # someone else is serving :4011; don't fight for the port
            time.sleep(60)
            continue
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
