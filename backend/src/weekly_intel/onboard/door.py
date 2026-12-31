"""Who may change this copy: its owner.

On the owner's own computer nobody else reaches the site, so nothing is asked. That holds only
if the site is bound to this computer and was opened by a local name: a tunnel, another machine
or a web page that points its own name here brings another name. In every other case the owner's
password is needed, and without a password nothing can be changed.
"""

from __future__ import annotations

import hashlib
import hmac
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Literal

SHORTEST = 12
LASTS = timedelta(days=30)
WRONG_IN_A_MINUTE = 5
Access = Literal["allowed", "password", "off"]


class WrongPasswordError(RuntimeError):
    pass


class TooManyAttemptsError(RuntimeError):
    pass


def is_local(host: str) -> bool:
    name = host.rpartition(":")[0] if host.rpartition(":")[2].isdigit() else host
    return name.lower() in ("localhost", "127.0.0.1", "[::1]")


class Door:
    def __init__(self, *, bound_to: str, password: str | None, now: Callable[[], datetime]) -> None:
        if password is not None and len(password) < SHORTEST:
            raise ValueError(f"WI_OWNER_PASSWORD needs at least {SHORTEST} characters")
        self._private = is_local(bound_to)
        self._password = None if password is None else password.encode()
        self._now = now
        self._wrong: deque[datetime] = deque(maxlen=WRONG_IN_A_MINUTE)

    def access(self, host: str, token: str) -> Access:
        if self._password is None:
            return "allowed" if self._private and is_local(host) else "off"
        until, _, _ = token.partition(".")
        current = until.isascii() and until.isdigit() and int(until) > self._now().timestamp()
        good = current and hmac.compare_digest(token.encode(), self._token(until).encode())
        return "allowed" if good else "password"

    def sign_in(self, password: str) -> str:
        """A token for ``LASTS``. A new password ends every token."""
        now = self._now()
        if len(self._wrong) == WRONG_IN_A_MINUTE and now - self._wrong[0] < timedelta(minutes=1):
            raise TooManyAttemptsError("Too many attempts. Try again in a minute")
        if self._password is None or not hmac.compare_digest(password.encode(), self._password):
            self._wrong.append(now)
            raise WrongPasswordError("The password is not correct")
        return self._token(str(int((now + LASTS).timestamp())))

    def _token(self, until: str) -> str:
        key = hashlib.sha256(b"filingtrace-owner:" + (self._password or b"")).digest()
        return f"{until}.{hmac.new(key, until.encode(), hashlib.sha256).hexdigest()}"
