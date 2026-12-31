"""What the site asks of a person's own copy: setup, the list of companies, and progress.

The read-only API has no part in this. Only the site's own server calls it, over the loopback
address or the private network of the containers, and passes on by which name the visitor opened
the site and the token of a visitor who signed in. ``Door`` decides.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request
from fastapi import Path as InPath
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from weekly_intel import __version__
from weekly_intel.api.app import problem
from weekly_intel.api.schemas import Problem
from weekly_intel.onboard.add import YEARS
from weekly_intel.onboard.door import Access, Door, TooManyAttemptsError, WrongPasswordError
from weekly_intel.onboard.permission import STATEMENT
from weekly_intel.onboard.scope import MAX_YEARS
from weekly_intel.onboard.watch import read_last_check
from weekly_intel.onboard.worker import TooManyError, Worker

router = APIRouter(prefix="/manage/v1")
COMPANY = r"^[A-Za-z0-9][A-Za-z0-9.-]{0,9}$"  # a ticker, or an SEC number


@dataclass(frozen=True)
class Copy:
    """A person's own copy, as the site sees it."""

    data: Path
    worker: Worker
    door: Door
    missing: Callable[[], bool]  # whether setup is still to be done
    contact_known: Callable[[], bool]
    listed: Callable[[], list[tuple[str, str]]]  # tickers and names
    set_up: Callable[[str, str], None]  # a name and an email address, after agreement
    refusals: tuple[type[Exception], ...]
    daily_requests: int


class ListedCompany(BaseModel):
    ticker: str
    name: str


class Activity(BaseModel):
    id: int
    kind: Literal["add", "remove"]
    company: str
    years: int
    state: Literal["waiting", "running", "done", "failed"]
    ticker: str | None
    steps: list[str]
    problem: str | None


class Check(BaseModel):
    running: bool
    tried: datetime | None
    finished: datetime | None
    next: datetime | None
    result: str | None


class Details(BaseModel):
    ready: bool
    contact_known: bool
    statement: str
    daily_requests: int
    companies: list[ListedCompany]
    activity: list[Activity]
    check: Check


class State(BaseModel):
    access: Access
    details: Details | None  # for the owner only


class SignIn(BaseModel):
    password: str = Field(max_length=200)


class Token(BaseModel):
    token: str


class SetUp(BaseModel):
    name: str = Field(default="", max_length=100)
    email: str = Field(default="", max_length=200)
    agreed: Literal[True]


class Add(BaseModel):
    company: str = Field(pattern=COMPANY)
    years: int = Field(default=YEARS, ge=1, le=MAX_YEARS)


def _copy(request: Request) -> Copy:
    return request.app.state.copy


def _access(
    own: Annotated[Copy, Depends(_copy)],
    x_site_host: Annotated[str, Header()] = "",
    x_owner_token: Annotated[str, Header()] = "",
) -> Access:
    return own.door.access(x_site_host, x_owner_token)


Own = Annotated[Copy, Depends(_copy)]
Allowed = Annotated[Access, Depends(_access)]


def _owner(access: Allowed) -> None:
    if access != "allowed":
        raise HTTPException(401, "Only the owner can do this")


OWNER = [Depends(_owner)]
REFUSED: dict[int | str, dict[str, object]] = {
    400: {"model": Problem, "description": "Not possible, and why"},
    401: {"model": Problem, "description": "Not the owner"},
}


@router.get("/state")
def state(own: Own, access: Allowed) -> State:
    return State(access=access, details=_details(own) if access == "allowed" else None)


def _details(own: Copy) -> Details:
    ready, last = not own.missing(), read_last_check(own.data)
    return Details(
        ready=ready,
        contact_known=own.contact_known(),
        statement=STATEMENT,
        daily_requests=own.daily_requests,
        companies=[ListedCompany(ticker=t, name=n) for t, n in own.listed()] if ready else [],
        activity=[Activity.model_validate(asdict(job)) for job in own.worker.jobs()],
        check=Check(
            running=own.worker.checking,
            tried=last.tried if last else None,
            finished=last.finished if last else None,
            next=last.next() if last else None,
            result=own.worker.result,
        ),
    )


@router.post("/sign-in", responses=REFUSED)
def sign_in(own: Own, asked: SignIn) -> Token:
    try:
        return Token(token=own.door.sign_in(asked.password))
    except WrongPasswordError as exc:
        raise HTTPException(401, str(exc)) from None
    except TooManyAttemptsError as exc:
        raise HTTPException(429, str(exc)) from None


@router.post("/setup", status_code=204, dependencies=OWNER, responses=REFUSED)
def set_up(own: Own, asked: SetUp) -> None:
    try:
        own.set_up(asked.name, asked.email)
    except own.refusals as exc:
        raise HTTPException(400, str(exc)) from None


@router.post("/companies", status_code=202, dependencies=OWNER, responses=REFUSED)
def add(own: Own, asked: Add) -> Activity:
    return _ask(own, "add", asked.company, asked.years)


@router.delete("/companies/{ticker}", status_code=202, dependencies=OWNER, responses=REFUSED)
def remove(own: Own, ticker: Annotated[str, InPath(pattern=COMPANY)]) -> Activity:
    return _ask(own, "remove", ticker)


def _ask(own: Copy, kind: Literal["add", "remove"], company: str, years: int = YEARS) -> Activity:
    if own.missing():
        raise HTTPException(400, "Setup is not finished")
    try:
        job = own.worker.ask(kind, company.upper(), years)
    except TooManyError as exc:
        raise HTTPException(400, str(exc)) from None
    return Activity.model_validate(asdict(job))


def create_site(own: Copy | None) -> FastAPI:
    """The service. Without a copy it can only describe itself."""
    app = FastAPI(
        title="FilingTrace management API",
        version=__version__,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
    )
    app.state.copy = own
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "updater"])
    app.add_exception_handler(HTTPException, problem)
    app.include_router(router)
    return app
