"""``python -m tests.serve_synthetic``: the API over a throwaway synthetic database.

For the browser tests. The database is created on the test server and dropped at the end;
the one briefing with interpretations comes from the double below, not from a model.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import tempfile
from datetime import date
from pathlib import Path
from types import FrameType

import uvicorn

from tests.conftest import ADMIN_URL_ENV
from tests.integration.conftest import TODAY, synthetic_pipeline
from weekly_intel.api.app import create_app
from weekly_intel.llm.gateway import ModelGateway, ModelReply, ModelRequest
from weekly_intel.settings import Settings


def double(request: ModelRequest) -> ModelReply:
    sheet = json.loads(request.user.split("<fact_sheet>")[1].split("</fact_sheet>")[0])
    top = sheet["signals"][0]
    claim = {
        "section": 6,
        "label": "interpretation",
        "ticker": top["ticker"],
        "confidence": "low",
        "text": f"A level of {top['now']['shown']} may deserve a closer look.",
        "evidence": [top["now"]["evidence"]],
    }
    return ModelReply("test-double", "end_turn", json.dumps({"claims": [claim]}), 0, 0)


def leave(_signal: int, _frame: FrameType | None) -> None:
    sys.exit(0)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    port = parser.parse_args().port
    # uvicorn stops on SIGTERM and then raises it again; exit so that the database is dropped.
    signal.signal(signal.SIGTERM, leave)
    with (
        tempfile.TemporaryDirectory() as root,
        synthetic_pipeline(os.environ[ADMIN_URL_ENV], Path(root)) as pipeline,
    ):
        pipeline.ingest(Path(root) / "synthetic" / "filings", today=TODAY)
        pipeline.extract()
        pipeline.compute()
        pipeline.review_hypotheses()
        pipeline.validate(Path(root) / "synthetic" / "filings")
        gateway = ModelGateway(pipeline.engine, double, simulated=True)
        pipeline.briefing(date(2026, 11, 2), gateway=gateway)
        for week in (date(2026, 8, 10), date(2026, 12, 14)):
            pipeline.briefing(week)
        settings = Settings(
            database_url=pipeline.engine.url.render_as_string(hide_password=False),
            config_dir=pipeline.config_dir,
            documents_dir=Path(root) / "documents",
        )
        uvicorn.run(create_app(settings), port=port, log_level="warning")


if __name__ == "__main__":
    main()
