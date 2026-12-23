"""The base of every refusal by the SEC gate, kept apart so all gate modules can share it."""

from __future__ import annotations


class SecRefusalError(Exception):
    """A request or startup the SEC gate refuses. Never a network or OS error."""

    reason = "refused"
