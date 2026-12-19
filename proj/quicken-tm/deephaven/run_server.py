"""The Deephaven server behind the Books app, as a plain Python process: no Docker.

    deephaven\\.pixi\\envs\\default\\python.exe deephaven\\run_server.py     (or `pixi run server` in deephaven\\)

Normally tools/serve_deephaven.py runs this in the background (the "Books Deephaven" task).

Embeds Deephaven 42.6 (pip `deephaven-server`) with the Java 17 from the Pixi env next to this
file, listens on 127.0.0.1:10001 only, uses anonymous auth, and runs app.d/ in application mode
(finance.py, web.py), as the Docker image did. The app.d scripts find the Parquet export
(deephaven/data/) through BOOKS_DATA, a file:/// URI: on Windows, parquet.read rejects C:\\ paths
(deephaven-compare VERIFIED_FACTS X11).

Windows workarounds, from deephaven-compare/server/run_server.py (VERIFIED_FACTS P1): the JVM's
DLL folders go on PATH, or the JVM crashes in jimage.dll; web storage directories are relative, or
startup fails with "Invalid path: /layouts". This file therefore runs with deephaven/ as the
working directory, and layouts and notebooks stay in data/storage/, where Docker kept them.
"""
from __future__ import annotations

import argparse
import os
import signal
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1", help="never 0.0.0.0: auth is anonymous")
    ap.add_argument("--port", type=int, default=10001)
    ap.add_argument("--heap", default="2g", help="JVM max heap")
    args = ap.parse_args()

    os.chdir(HERE)
    java_home = Path(os.environ.get("JAVA_HOME") or Path(sys.prefix) / "Library" / "lib" / "jvm")
    if not (java_home / "bin" / "server" / "jvm.dll").exists():
        sys.exit(f"No Java 17 at {java_home}. Run `pixi install` in {HERE}, or set JAVA_HOME.")
    os.environ["JAVA_HOME"] = str(java_home)
    dll_dirs = [java_home / "bin", java_home / "bin" / "server"]
    os.environ["PATH"] = os.pathsep.join([*map(str, dll_dirs), os.environ.get("PATH", "")])
    for d in dll_dirs:
        os.add_dll_directory(str(d))
    os.environ["BOOKS_DATA"] = (HERE / "data").as_uri()  # read by app.d/*.py, in this same process

    jvm_args = [
        f"-Xmx{args.heap}",
        "-DAuthHandlers=io.deephaven.auth.AnonymousAuthenticationHandler",
        f"-Ddeephaven.application.dir={HERE / 'app.d'}",
        "-Dweb.storage.layout.directory=data/storage/layouts",
        "-Dweb.storage.notebook.directory=data/storage/notebooks",
    ]

    from deephaven_server import Server  # must start before anything imports `deephaven`

    Server(host=args.host, port=args.port, jvm_args=jvm_args).start()
    print(f"\nDeephaven is up: http://{args.host}:{args.port}/ide/  (Books data: {os.environ['BOOKS_DATA']})", flush=True)

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    stop.wait()


if __name__ == "__main__":
    main()
