"""The execution plan, and the authorization a person writes for it. Nothing here sends.

**The plan** (``execution_plan``) is everything a run will do that can be fixed before it
starts: mode, campaign, role, companies, forms, window and cutoff, kinds of request, hosts,
limits, the SEC ledger, the parent run for a supplemental run, and a hash of the planning
code. The requests themselves are derived from downloaded documents, by that code, so the
code is part of the plan. ``plan_hash`` is the SHA-256 of its canonical JSON.

**The authorization** is a small JSON file that a person writes, never this program. It
names the plan's hash and repeats the plan's terms, so a reader can see what is being
allowed. It is accepted (``load_authorization``) only if:

- it is a plain, private file of strict JSON in the documented format, with no unknown or
  repeated field, and ``permit_real_execution`` is ``true``;
- every term equals the plan's, and its hash is the plan's. A changed plan, a broader or
  narrower scope, another role, campaign, parent, ledger or cutoff, all fail;
- it was created no later than now, has not expired, and is valid for at most seven days;
- it allows at most 600 requests, the campaign policy.

The SEC ledger adds what a file cannot know: revocations, and that one authorization is used
by one run only (``campaign.SecLedger.join``). The file holds no identity and no secret.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import stat
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from weekly_intel.collect.campaign import MIN_INTERVAL, POLICY_LIMIT, Grant
from weekly_intel.collect.sec import MAX_REDIRECTS, SEC_HOSTS
from weekly_intel.spike_a.scope import FORMS, O18_TARGET, Scope, companyfacts_url, submissions_url

AUTHORIZATION_FORMAT = "weekly-intel/sec-authorization/1"
PLAN_FORMAT = "weekly-intel/spike-a-plan/1"
MAX_VALIDITY = timedelta(days=7)
CLOCK_SKEW = timedelta(minutes=5)
MAX_FILE_BYTES = 64 * 1024
_ID = r"^[a-z0-9][a-z0-9-]{7,63}$"
_HASH = r"^[0-9a-f]{64}$"
# The code that decides on requests, including the rule for what a schema needs.
PLANNER = (
    "scope.py",
    "plan.py",
    "walk.py",
    "../extract/linkbase_needs.py",
    "../extract/locations.py",
    "../extract/schema.py",
    "../extract/xmlsafe.py",
)
RESOURCES = {
    "primary": [
        "R1 submissions JSON and the older pages the window reaches",
        "R2 Company Facts JSON",
        "R3 filing directory listings (index.json)",
        "R4 the instance file of each filing",
        "R5 the extension schemas",
        "R6 the definition linkbase of each filing, and any other its schemas need for facts",
        "R6 every linkbase and FilingSummary.xml of the latest 10-K and 10-Q",
    ],
    "supplemental": [
        "R1 submissions JSON of the target company, and older pages back to stage 1",
        "R3 the directory listing of the target filing and its year's missing 10-Qs",
        "R4 the instance file of each of those filings",
    ],
}


class AuthorizationError(ValueError):
    """The authorization does not allow this plan. Nothing was sent."""


def planner_fingerprint() -> str:
    """SHA-256 of the code that turns documents into requests."""
    package = Path(__file__).resolve().parent
    hasher = hashlib.sha256()
    for name in PLANNER:
        hasher.update(name.encode() + b"\0" + (package / name).read_bytes())
    return hasher.hexdigest()


def execution_plan(
    *,
    mode: str,
    campaign: str,
    role: str,
    scope: Scope,
    as_of: date,
    ledger_id: str,
    ledger_genesis: str | None,
    runner_version: str,
    parent: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The plan of one run, as plain data. Only plain data, so it hashes the same anywhere."""
    supplemental = role == "supplemental"
    return {
        "format": PLAN_FORMAT,
        "mode": mode,
        "campaign_id": campaign,
        "role": role,
        "companies": [{"ticker": c.ticker, "cik": c.cik} for c in scope.companies],
        "forms": list(FORMS),
        "window": {"quarters": scope.quarters, "cutoff": str(as_of)},
        "resources": RESOURCES[role],
        "fixed_requests": [
            url
            for c in scope.companies
            for url in (
                (submissions_url(c.cik),)
                if supplemental
                else (submissions_url(c.cik), companyfacts_url(c.cik))
            )
        ],
        "hosts": sorted(SEC_HOSTS),
        "methods": ["GET"],
        "limits": {
            "campaign_requests": scope.max_requests,  # the ledger holds the campaign to it
            "run_requests": scope.max_requests,
            "file_bytes": scope.max_file_bytes,
            "free_bytes": scope.min_free_bytes,
            "requests_per_second": round(1 / MIN_INTERVAL),
            "redirects": MAX_REDIRECTS,
        },
        "parent": parent,
        "target": {
            "observation": O18_TARGET.observation,
            "ticker": O18_TARGET.ticker,
            "form": O18_TARGET.form,
            "fiscal_year": O18_TARGET.fiscal_year,
        }
        if supplemental
        else None,
        "ledger_id": ledger_id,
        "ledger_genesis": ledger_genesis,
        "runner_version": runner_version,
        "planner_sha256": planner_fingerprint(),
    }


def plan_hash(plan: dict[str, Any]) -> str:
    encoded = json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class _Company(_Strict):
    ticker: str
    cik: str


class _Window(_Strict):
    quarters: int
    cutoff: str


class _Parent(_Strict):
    run_id: str
    completed_by_event: int
    event_hash: str
    as_of: str
    runner_version: str


class _Target(_Strict):
    observation: str
    ticker: str
    form: str
    fiscal_year: int


class AuthorizationFile(_Strict):
    format: Literal["weekly-intel/sec-authorization/1"]
    authorization_id: str = Field(pattern=_ID)
    permit_real_execution: Literal[True]
    campaign_id: str = Field(pattern=_ID)
    role: Literal["primary", "supplemental"]
    plan_hash: str = Field(pattern=_HASH)
    ledger_id: str = Field(min_length=1, max_length=64)
    ledger_genesis: str = Field(pattern=_HASH)
    companies: list[_Company] = Field(min_length=1)
    forms: list[str] = Field(min_length=1)
    window: _Window
    parent: _Parent | None
    target: _Target | None
    hosts: list[str] = Field(min_length=1)
    methods: list[Literal["GET"]] = Field(min_length=1)
    max_requests: int = Field(ge=1, le=POLICY_LIMIT)
    created_at: str
    expires_at: str

    @field_validator("permit_real_execution", mode="before")
    @classmethod
    def _exactly_true(cls, value: object) -> object:
        """Only JSON ``true``: not 1, not "true". In Python, 1 == True."""
        if value is not True:
            raise ValueError("must be exactly true")
        return value

    @field_validator("created_at", "expires_at")
    @classmethod
    def _aware(cls, value: str) -> str:
        moment = datetime.fromisoformat(value)
        if moment.tzinfo is None or moment.utcoffset() is None:
            raise ValueError("needs a time zone")
        return value


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("a field appears twice")
    return dict(pairs)


def _read(path: Path) -> tuple[bytes, Any]:
    """The file's bytes, checked and read through one descriptor, so that nothing swapped in
    between the check and the read is used. A link is refused when opened (``O_NOFOLLOW``)."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        raise AuthorizationError(f"no authorization at {path}") from None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise AuthorizationError("the authorization must be a plain file, not a link") from None
        raise AuthorizationError(f"the authorization cannot be read: {exc.strerror}") from None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise AuthorizationError("the authorization must be a plain file")
        if info.st_uid != os.getuid():
            raise AuthorizationError("the authorization must belong to the user who runs it")
        if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise AuthorizationError("the authorization must not be writable by others")
        if info.st_size > MAX_FILE_BYTES:
            raise AuthorizationError("the authorization file is too large")
        data = b""
        while len(data) <= MAX_FILE_BYTES and (chunk := os.read(descriptor, 65536)):
            data += chunk
    finally:
        os.close(descriptor)
    if len(data) > MAX_FILE_BYTES:
        raise AuthorizationError("the authorization file is too large")
    try:
        return data, json.loads(data, object_pairs_hook=_no_duplicates)
    except ValueError as exc:
        raise AuthorizationError(f"the authorization is not valid JSON: {exc}") from None


def load_authorization(path: Path, plan: dict[str, Any], *, now: datetime) -> Grant:
    """The grant for ``plan``, or ``AuthorizationError`` saying why there is none."""
    data, document = _read(path)
    try:
        authorization = AuthorizationFile.model_validate(document)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(map(str, e['loc'])) or 'document'}: {e['msg']}"
            for e in exc.errors(include_input=False, include_url=False)
        )
        raise AuthorizationError(f"the authorization is not valid: {problems}") from None
    created = datetime.fromisoformat(authorization.created_at)
    expires = datetime.fromisoformat(authorization.expires_at)
    if created > now + CLOCK_SKEW:
        raise AuthorizationError("the authorization was created in the future")
    if expires <= created:
        raise AuthorizationError("the authorization expires before it was created")
    if expires - created > MAX_VALIDITY:
        raise AuthorizationError("an authorization may be valid for at most seven days")
    if expires <= now:
        raise AuthorizationError("the authorization has expired")
    terms = {
        "campaign_id": plan["campaign_id"],
        "role": plan["role"],
        "ledger_id": plan["ledger_id"],
        "ledger_genesis": plan["ledger_genesis"],
        "companies": plan["companies"],
        "forms": plan["forms"],
        "window": plan["window"],
        "parent": plan["parent"],
        "target": plan["target"],
        "hosts": plan["hosts"],
        "methods": plan["methods"],
    }
    given = authorization.model_dump()
    differ = sorted(name for name, value in terms.items() if given[name] != value)
    if differ:
        raise AuthorizationError(f"the authorization does not match the plan: {', '.join(differ)}")
    if plan["mode"] != "real":
        raise AuthorizationError("only a real run takes an authorization")
    if authorization.plan_hash != plan_hash(plan):
        raise AuthorizationError("the authorization is for another plan (plan_hash differs)")
    return Grant(
        id=authorization.authorization_id,
        digest=hashlib.sha256(data).hexdigest(),
        expires_at=expires.astimezone(UTC).timestamp(),
        limit=authorization.max_requests,
    )


def template(plan: dict[str, Any]) -> dict[str, Any]:
    """The fields a person would fill in, for this plan. It authorizes nothing.

    ``permit_real_execution`` is false and the id and times are placeholders, so it fails
    validation until a person deliberately supplies each of them.
    """
    return {
        "format": AUTHORIZATION_FORMAT,
        "authorization_id": "REPLACE: a new id, lowercase letters, digits and hyphens",
        "permit_real_execution": False,
        "campaign_id": plan["campaign_id"],
        "role": plan["role"],
        "plan_hash": plan_hash(plan),
        "ledger_id": plan["ledger_id"],
        "ledger_genesis": plan["ledger_genesis"],
        "companies": plan["companies"],
        "forms": plan["forms"],
        "window": plan["window"],
        "parent": plan["parent"],
        "target": plan["target"],
        "hosts": plan["hosts"],
        "methods": plan["methods"],
        "max_requests": f"REPLACE: at most {plan['limits']['campaign_requests']}",
        "created_at": "REPLACE: an ISO 8601 time with a time zone",
        "expires_at": "REPLACE: at most seven days after created_at",
    }
