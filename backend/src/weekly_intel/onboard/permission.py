"""The installation's permission to download from SEC, given once by the person who owns it.

Setup shows ``STATEMENT``, in the terminal or on the site, and writes the permission only after
the person agreed. It is bound to the installation's SEC ledger, so a copy of it permits nothing
elsewhere, and it sets how many requests a day may be sent. Every collection takes a grant from
it, which the ledger records and holds to that number. Deleting the file ends the permission.

The gate's own rules do not depend on it: the declared contact, five requests a second, and the
pauses after a refusal apply whatever the permission says.
"""

from __future__ import annotations

import hashlib
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from weekly_intel.collect.campaign import Grant, LedgerState
from weekly_intel.durable import replace_file

FILE = "sec-permission.json"
DAILY_REQUESTS = 1000
MAX_DAILY_REQUESTS = 5000
GRANT_LASTS = timedelta(hours=6)
STATEMENT = (
    "FilingTrace will download public filings from SEC for the companies you add. SEC asks every "
    "automated program to state who runs it, so each request carries the name and email address "
    "you give here. FilingTrace sends at most five requests a second, and stops when SEC refuses."
)


class PermissionMissingError(RuntimeError):
    """The owner has not permitted downloads, or the permission is not this installation's."""


class Permission(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    format: Literal["filingtrace-permission/1"] = "filingtrace-permission/1"
    id: str = Field(min_length=8)
    accepted_at: AwareDatetime
    statement: str
    ledger_id: str
    ledger_genesis: str
    daily_requests: int = Field(ge=1, le=MAX_DAILY_REQUESTS)

    def check(self, ledger: LedgerState) -> None:
        if (self.ledger_id, self.ledger_genesis) != (ledger.ledger_id, ledger.genesis):
            raise PermissionMissingError(
                "the permission belongs to another installation: run wi setup"
            )

    def grant(self, run: str, *, now: datetime, limit: int) -> Grant:
        """What the ledger records for one run: a few hours, and at most ``limit`` requests."""
        digest = hashlib.sha256(self.model_dump_json().encode()).hexdigest()
        return Grant(f"{self.id}/{run}", digest, (now + GRANT_LASTS).timestamp(), limit)


def write_permission(
    directory: Path, ledger: LedgerState, *, now: datetime, daily_requests: int = DAILY_REQUESTS
) -> Permission:
    """Record what the person agreed to. Only setup calls this, after they agreed."""
    permission = Permission(
        id=str(uuid.uuid4()),
        accepted_at=now,
        statement=STATEMENT,
        ledger_id=ledger.ledger_id,
        ledger_genesis=ledger.genesis,
        daily_requests=daily_requests,
    )
    write_private(directory / FILE, permission.model_dump_json(indent=2) + "\n")
    return permission


def write_private(path: Path, content: str) -> None:
    replace_file(path, content.encode())
    os.chmod(path, 0o600)


def read_permission(directory: Path) -> Permission:
    path = directory / FILE
    try:
        return Permission.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        raise PermissionMissingError("downloads are not permitted yet: run wi setup") from None
    except ValidationError:
        raise PermissionMissingError(f"{path} is not valid: run wi setup") from None
