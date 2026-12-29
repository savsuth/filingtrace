"""FastAPI application factory. Run with: uvicorn weekly_intel.api.app:create_app --factory"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException

from weekly_intel import __version__
from weekly_intel.api.routes import router as product_router
from weekly_intel.api.schemas import Health, Problem, Readiness
from weekly_intel.db.session import MAX_CONNECTIONS, create_db_engine
from weekly_intel.settings import Settings, load_settings

router = APIRouter(prefix="/api/v1", tags=["health"])


@router.get("/health", response_model=Health, summary="Liveness")
def health() -> Health:
    return Health(status="ok", version=__version__)


@router.get(
    "/health/ready",
    response_model=Readiness,
    summary="Readiness: the database answers",
    responses={503: {"model": Problem, "description": "Database unavailable"}},
)
def ready(request: Request) -> Readiness | JSONResponse:
    engine: Engine = request.app.state.engine
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError:
        problem = Problem(title="Database unavailable", status=503)
        return JSONResponse(
            status_code=503,
            content=problem.model_dump(),
            media_type="application/problem+json",
        )
    return Readiness(status="ready", database="ok")


async def problem(_: Request, exc: Exception) -> JSONResponse:
    """An HTTPException as RFC 9457 problem details."""
    status, title = (
        (exc.status_code, str(exc.detail)) if isinstance(exc, HTTPException) else (500, "Error")
    )
    body = Problem(title=title, status=status)
    return JSONResponse(body.model_dump(), status, media_type="application/problem+json")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    engine = create_db_engine(settings.database_url)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
        try:
            yield
        finally:
            engine.dispose()

    app = FastAPI(
        lifespan=lifespan,
        title="weekly-intel API",
        version=__version__,
        openapi_url="/api/v1/openapi.json",
        docs_url="/api/v1/docs",
        redoc_url=None,
    )
    app.state.engine = engine
    app.state.turns = asyncio.Semaphore(MAX_CONNECTIONS)
    app.state.reports_dir = settings.data_dir / "reports"
    app.add_exception_handler(HTTPException, problem)
    app.include_router(router)
    app.include_router(product_router)
    return app


def openapi_document() -> dict[str, object]:
    """The OpenAPI document, built without connecting to a database."""
    offline = Settings(
        database_url="postgresql+psycopg://openapi@localhost/unused",
        config_dir=Path("config"),
        documents_dir=Path("data/documents"),
    )
    return create_app(offline).openapi()
