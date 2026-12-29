"""A Deephaven server in its own process, for tests: python dh_server.py PORT"""
import sys
import time

from deephaven_server import Server

Server(port=int(sys.argv[1]), jvm_args=["-Xmx2g", "-DAuthHandlers=io.deephaven.auth.AnonymousAuthenticationHandler"]).start()
print("ready", flush=True)
time.sleep(float(sys.argv[2]) if len(sys.argv) > 2 else 600)
