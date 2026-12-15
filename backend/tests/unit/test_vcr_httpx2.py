"""Compatibility test: vcrpy records and replays httpx2 traffic (offline, local server)."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx2
import pytest
import vcr

# vcrpy ships no type information; this is the one typed entry point the tests use.
use_cassette: Callable[..., AbstractContextManager[object]] = vcr.use_cassette  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]


class _Handler(BaseHTTPRequestHandler):
    hits = 0

    def do_GET(self) -> None:
        type(self).hits += 1
        body = b'{"filings": 1}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture
def local_server() -> Iterator[str]:
    _Handler.hits = 0
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/submissions.json"
    finally:
        server.shutdown()
        server.server_close()


def test_vcrpy_records_then_replays_httpx2(local_server: str, tmp_path: Path) -> None:
    cassette = str(tmp_path / "httpx2.yaml")

    with use_cassette(cassette, record_mode="once"), httpx2.Client() as client:
        recorded = client.get(local_server)
    assert recorded.json() == {"filings": 1}
    assert _Handler.hits == 1
    assert Path(cassette).exists()

    with use_cassette(cassette, record_mode="none"), httpx2.Client() as client:
        replayed = client.get(local_server)

    assert replayed.json() == {"filings": 1}
    assert _Handler.hits == 1, "replay must not reach the server"
