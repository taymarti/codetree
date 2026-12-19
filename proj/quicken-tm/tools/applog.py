"""A log file that a supervisor and the child process it starts can both append to (Windows).

open(path, "a") is not appending at the OS level: Python seeks to the end before each of its own
writes, but a child given that file as stdout writes at its own offset, overwriting the lines the
supervisor adds in between (web/server.log has "] started vite" lines cut that way). A handle
opened with only FILE_APPEND_DATA always writes at the end of the file, in every process that
holds it. It is also opened with FILE_SHARE_DELETE, so the log can be rotated while a child has it.
"""
from __future__ import annotations

import ctypes
import msvcrt
import os
from ctypes import wintypes
from pathlib import Path

_FILE_APPEND_DATA = 0x0004
_SYNCHRONIZE = 0x00100000
_FILE_SHARE_READ_WRITE_DELETE = 0x7
_OPEN_ALWAYS = 4
_FILE_ATTRIBUTE_NORMAL = 0x80
_INVALID_HANDLE = wintypes.HANDLE(-1).value

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateFileW.restype = wintypes.HANDLE
_kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                  wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]


def open_append(path: Path):
    """An unbuffered binary file that always appends; pass it as a child's stdout, or write bytes."""
    handle = _kernel32.CreateFileW(str(path), _FILE_APPEND_DATA | _SYNCHRONIZE, _FILE_SHARE_READ_WRITE_DELETE,
                                   None, _OPEN_ALWAYS, _FILE_ATTRIBUTE_NORMAL, None)
    if handle in (None, _INVALID_HANDLE):
        raise ctypes.WinError(ctypes.get_last_error())
    return os.fdopen(msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_APPEND), "ab", buffering=0)


def rotate(path: Path, max_bytes: int = 5_000_000) -> None:
    """Move path to path.1 once it is past max_bytes (a child still writing keeps the old file)."""
    if path.exists() and path.stat().st_size > max_bytes:
        try:
            path.replace(path.with_suffix(path.suffix + ".1"))
        except OSError:
            pass  # opened elsewhere without delete sharing; try again next time


def note(path: Path, who: str, msg: str) -> None:
    import datetime as dt
    rotate(path)
    with open_append(path) as f:
        f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} [{who}] {msg}\n".encode("utf-8"))
