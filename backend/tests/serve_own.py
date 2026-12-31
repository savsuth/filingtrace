"""``python -m tests.serve_own``: a person's own copy that starts with nothing.

For the browser tests. Both services run in this process, on two ports, over a throwaway
database. SEC and the other publishers are mocks: the companies are invented, and nothing
reaches the network. Setup is still to be done, so the browser goes through it as a new owner.
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
import tempfile
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest
import uvicorn

from tests.conftest import ADMIN_URL_ENV, set_ledger_day
from tests.integration.added import invented_documents, new_bench
from tests.integration.conftest import synthetic_pipeline
from tests.serve_synthetic import leave
from weekly_intel.api.app import create_app
from weekly_intel.collect.campaign import SecLedger
from weekly_intel.onboard import cli
from weekly_intel.onboard.add import Installation
from weekly_intel.onboard.site import create_site
from weekly_intel.onboard.worker import Worker
from weekly_intel.settings import Settings


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--manage-port", type=int, required=True)
    ports = parser.parse_args()
    signal.signal(signal.SIGTERM, leave)
    with (
        pytest.MonkeyPatch.context() as patch,
        tempfile.TemporaryDirectory() as root,
        synthetic_pipeline(os.environ[ADMIN_URL_ENV], Path(root)) as pipeline,
    ):
        set_ledger_day(patch)
        documents = invented_documents(Path(root) / "pages")
        bench = new_bench(pipeline, Path(root), documents, ready=False)
        settings = Settings(
            database_url=pipeline.engine.url.render_as_string(hide_password=False),
            config_dir=bench.at.pipeline.config_dir,
            data_dir=bench.at.data,
        )

        def ledger(*, create: bool = False) -> tuple[None, SecLedger]:
            path = bench.at.data / "ledger"
            return None, SecLedger.create(path) if create else SecLedger(path)

        @contextmanager
        def opened() -> Generator[Installation]:
            yield bench.at

        patch.setattr(cli, "installation_ledger", ledger)
        worker = Worker(opened, cli.TRY_AGAIN, print)
        site = create_site(cli.own_copy(settings, worker))
        manage = uvicorn.Server(uvicorn.Config(site, port=ports.manage_port, log_level="warning"))

        def work() -> None:
            while True:
                worker.wait(60)

        threading.Thread(target=manage.run, daemon=True).start()
        threading.Thread(target=work, daemon=True).start()
        uvicorn.run(create_app(settings), port=ports.port, log_level="warning")
    sys.exit(0)


if __name__ == "__main__":
    main()
