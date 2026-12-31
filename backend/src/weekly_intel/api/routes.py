"""The read-only endpoints (PLAN.md section 10)."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Generator
from datetime import date
from pathlib import Path as PathOnDisk
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import Connection, Engine

from weekly_intel.api import queries, schemas
from weekly_intel.publish.crosscompany import CrossCompany

NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {"model": schemas.Problem, "description": "Not found"}
}
router = APIRouter(prefix="/api/v1")


async def turn(request: Request) -> AsyncGenerator[None]:
    """Wait for a database connection to be free without holding a thread. The requests that
    have one need a thread to finish and give it back."""
    async with request.app.state.turns:
        yield


def snapshot(request: Request, _: Annotated[None, Depends(turn)]) -> Generator[Connection]:
    """One read-only snapshot per request, so its parts cannot disagree."""
    engine: Engine = request.app.state.engine
    options = {"isolation_level": "REPEATABLE READ", "postgresql_readonly": True}
    with engine.connect().execution_options(**options) as connection:
        yield connection


Db = Annotated[Connection, Depends(snapshot)]
Ticker = Annotated[str, Path(pattern=r"^[A-Za-z][A-Za-z0-9.-]{0,9}$")]


def _chosen(
    db: Db,
    company: Annotated[list[str], Query(max_length=50)] = [],  # noqa: B006 (FastAPI copies)
) -> list[str]:
    """Tickers in place of a named group, each once."""
    chosen = list(dict.fromkeys(t.upper() for t in company))
    if not queries.known(db, chosen):
        raise HTTPException(404, "No such company")
    return chosen


Chosen = Annotated[list[str], Depends(_chosen)]


def _found[T](value: T | None, what: str) -> T:
    if value is None:
        raise HTTPException(404, f"No {what}")
    return value


@router.get("/status", tags=["status"])
def get_status(db: Db) -> schemas.Status:
    return queries.status(db)


@router.get("/companies", tags=["companies"])
def list_companies(db: Db) -> list[schemas.Company]:
    return queries.companies(db)


@router.get("/companies/{ticker}", tags=["companies"], responses=NOT_FOUND)
def get_company(db: Db, ticker: Ticker) -> schemas.CompanyDetail:
    return _found(queries.company(db, ticker), f"company {ticker}")


@router.get("/companies/{ticker}/metrics", tags=["companies"], responses=NOT_FOUND)
def get_company_metrics(db: Db, ticker: Ticker) -> list[schemas.MetricSeries]:
    _found(queries.company(db, ticker), f"company {ticker}")
    return queries.metric_series(db, ticker)


@router.get(
    "/companies/{ticker}/segments",
    tags=["companies"],
    responses=NOT_FOUND,
    summary="Revenue growth by segment, from each report's own figures",
)
def get_company_segments(db: Db, ticker: Ticker) -> list[schemas.SegmentReport]:
    _found(queries.company(db, ticker), f"company {ticker}")
    return queries.segments(db, ticker)


@router.get(
    "/companies/{ticker}/figures",
    tags=["companies"],
    responses=NOT_FOUND,
    summary="The filed figures quarter by quarter",
)
def get_company_figures(db: Db, ticker: Ticker) -> list[schemas.FigureSeries]:
    found = _found(queries.company(db, ticker), f"company {ticker}")
    return queries.figures(db, found.ticker)


@router.get(
    "/companies/{ticker}/report",
    tags=["companies"],
    responses=NOT_FOUND,
    summary="The company report last written by `wi company-report`",
)
def get_company_report(request: Request, db: Db, ticker: Ticker) -> schemas.CompanyReport:
    found = _found(queries.company(db, ticker), f"company {ticker}")
    directory: PathOnDisk = request.app.state.reports_dir
    return _found(queries.report(db, directory, found.ticker), f"report on {ticker}")


@router.get(
    "/companies/{ticker}/validation",
    tags=["companies"],
    responses=NOT_FOUND,
    summary="Which figures were checked against printed statements, and with what result",
)
def get_company_validation(db: Db, ticker: Ticker) -> schemas.ValidationReport:
    _found(queries.company(db, ticker), f"company {ticker}")
    return schemas.ValidationReport(
        figures=sorted(queries.validations(db, ticker.upper()).values(), key=lambda v: v.figure)
    )


@router.get("/metrics", tags=["companies"], summary="Definitions of the calculated metrics")
def list_metrics(db: Db) -> list[schemas.MetricDefinition]:
    return queries.metric_definitions(db)


@router.get("/peer-groups", tags=["peer groups"])
def list_peer_groups(db: Db) -> list[schemas.PeerGroup]:
    return queries.peer_groups(db)


@router.get("/peer-groups/{slug}/compare", tags=["peer groups"], responses=NOT_FOUND)
def compare_peers(
    db: Db,
    slug: str,
    metric: str,
    chosen: Chosen,
    quarter: Annotated[str | None, Query(pattern=r"^\d{4}Q[1-4]$")] = None,
) -> schemas.PeerComparison:
    return _found(
        queries.compare(db, slug, metric, quarter, chosen), f"group {slug} with metric {metric}"
    )


@router.get(
    "/comparison",
    tags=["peer groups"],
    summary="The core or chosen companies side by side, with what cannot be compared and why",
    responses=NOT_FOUND,
)
def get_comparison(db: Db, chosen: Chosen) -> CrossCompany | None:
    return queries.comparison(db, chosen)


@router.get("/coverage", tags=["status"])
def get_coverage(db: Db) -> list[schemas.CoverageRow]:
    return queries.coverage(db)


@router.get("/briefings", tags=["briefings"])
def list_briefings(db: Db) -> list[schemas.BriefingSummary]:
    return queries.briefings(db)


@router.get(
    "/briefings/{week}.md",
    tags=["briefings"],
    response_class=PlainTextResponse,
    responses=NOT_FOUND,
    summary="The briefing as Markdown",
)
def download_briefing(db: Db, week: date) -> PlainTextResponse:
    markdown = _found(queries.briefing_markdown(db, week), f"briefing for {week}")
    return PlainTextResponse(
        markdown,
        media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="briefing-{week}.md"'},
    )


@router.get("/briefings/{week}", tags=["briefings"], responses=NOT_FOUND)
def get_briefing(db: Db, week: date) -> schemas.Briefing:
    return _found(queries.briefing(db, week), f"briefing for {week}")


@router.get("/hypotheses", tags=["hypotheses"])
def list_hypotheses(db: Db) -> list[schemas.Hypothesis]:
    return queries.hypotheses(db)


@router.get(
    "/evidence/{evidence_id}",
    tags=["evidence"],
    responses=NOT_FOUND,
    summary="What a claim rests on, back to the filed facts",
)
def get_evidence(
    db: Db, evidence_id: Annotated[str, Path(pattern=r"^[MFHXC][1-9]\d{0,17}$")]
) -> schemas.Evidence:
    found = queries.evidence(db, evidence_id[0], int(evidence_id[1:]))
    return _found(found, f"evidence {evidence_id}")
