"""Review tooling, not part of the release: refuse and record any non-loopback connection.

Put this directory on PYTHONPATH and every Python interpreter that inherits the environment
imports it at start-up (``site`` imports ``sitecustomize``). It replaces the socket entry
points that Python-level networking uses (httpx2 and httpcore included):

- ``socket.getaddrinfo`` for any host other than localhost, 127.0.0.1 or ::1;
- ``socket.socket.connect`` and ``connect_ex`` to any internet address that is not loopback;
- ``socket.create_connection``, through the two above.

Each refusal raises ``OSError`` and appends one line to the file named by
``LOOPBACK_GUARD_LOG``, so an attempt is visible even when the code under test catches the
error. The reviewer checks that the file stays empty.

Limits: C libraries that open their own sockets (libpq, used by psycopg for the test
database) are not seen; a subprocess started with an environment that drops PYTHONPATH is
not guarded.
"""

from __future__ import annotations

import os
import socket

_LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1", "ip6-localhost"}
_original_getaddrinfo = socket.getaddrinfo
_original_connect = socket.socket.connect
_original_connect_ex = socket.socket.connect_ex


def _record(what: str) -> None:
    path = os.environ.get("LOOPBACK_GUARD_LOG")
    if path:
        with open(path, "a", encoding="utf-8") as log:
            log.write(f"{os.getpid()} {what}\n")


def _loopback_address(address: object) -> bool:
    if not isinstance(address, tuple) or not address:
        return True  # AF_UNIX paths and other non-internet families
    host = str(address[0])
    return host in _LOOPBACK_NAMES or host.startswith("127.") or host == "::ffff:127.0.0.1"


def _getaddrinfo(host, *args, **kwargs):
    name = host.decode() if isinstance(host, bytes) else host
    if name is not None and str(name).lower().rstrip(".") not in _LOOPBACK_NAMES:
        _record(f"getaddrinfo {name!r}")
        raise OSError(f"loopback_only: lookup of {name!r} refused during review")
    return _original_getaddrinfo(host, *args, **kwargs)


def _connect(self, address):
    if not _loopback_address(address):
        _record(f"connect {address!r}")
        raise OSError(f"loopback_only: connection to {address!r} refused during review")
    return _original_connect(self, address)


def _connect_ex(self, address):
    if not _loopback_address(address):
        _record(f"connect_ex {address!r}")
        raise OSError(f"loopback_only: connection to {address!r} refused during review")
    return _original_connect_ex(self, address)


socket.getaddrinfo = _getaddrinfo
socket.socket.connect = _connect
socket.socket.connect_ex = _connect_ex
