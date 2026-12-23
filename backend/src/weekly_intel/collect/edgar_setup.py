"""Put edgartools behind the SEC gate. Call ``configure_edgartools`` before ``import edgar``.

edgartools 6.6.0 sends every request through ``edgar.httpclient.HTTP_MGR``, an
``httpxthrottlecache.HttpxThrottleCache`` that its client helpers read at call time.
``configure_edgartools`` replaces it with ``GatedThrottleCache``, whose transports are
the gateway's ``SecTransport``: edgartools' requests, retries and redirect hops then pass
the same host and identity checks, cross-process lock, shared budget and ledger as ours.

This depends on private API, pinned by exact versions and checked before use:
``HttpxThrottleCache._get_transport``, ``_get_async_transport`` and
``_get_httpx_transport_params`` (overridden here), and ``HTTP_MGR`` being the one manager
edgartools reads. ``tests/unit/test_edgar_setup.py`` pins the network call sites inside
both packages, so a new direct network path fails the tests.

Fail closed, in this order:

1. Before anything else, every ``HttpxThrottleCache`` that is not ``GatedThrottleCache``
   gets transports that refuse; so the manager edgartools builds when it is imported,
   and any built later, cannot send.
2. Checks: edgar not imported yet, exact versions, a writable and isolated data dir, the
   private names present. Then edgar is imported and ``HTTP_MGR`` set to a stand-in
   that raises on any use, until the gated manager replaces it.
3. The gated manager is installed only after every check has passed; a final check
   proves edgartools' client helpers send through it.

If any step fails, ``EdgarIntegrationError`` is raised and edgartools stays unable to
send even if the caller catches it: ``HTTP_MGR`` is the raising stand-in, and if edgar
was not imported yet, importing it is refused for the rest of the process.

edgartools' own disk cache is disabled (weekly-intel keeps its own document store); that
does not affect parsing files already on disk. Async requests are refused: the gate and
the lock are synchronous.
"""

from __future__ import annotations

import dataclasses
import importlib
import importlib.abc
import importlib.machinery
import importlib.metadata
import logging
import os
import sys
import tempfile
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from types import ModuleType
from typing import Any, NoReturn

import httpx2
from httpxthrottlecache import HttpxThrottleCache

from weekly_intel.collect.sec import (
    AsyncRequestRefusedError,
    SecGateway,
    SecRefusalError,
    SecTransport,
)

logger = logging.getLogger(__name__)
EXPECTED_VERSIONS = {"edgartools": "6.6.0", "httpxthrottlecache": "0.7.0"}
_MANAGER_ATTRIBUTES = (
    "_get_transport",
    "_get_async_transport",
    "_get_httpx_transport_params",
    "http_client",
    "close",
)
_MANAGER_FIELDS = ("httpx_params", "cache_mode", "rate_limiter_enabled", "user_agent_factory")
_HTTPCLIENT_ATTRIBUTES = (
    "HTTP_MGR",
    "http_client",
    "uncached_http_client",
    "async_http_client",
)


class EdgarIntegrationError(RuntimeError):
    """edgartools cannot be put behind the SEC gate; it is left unable to send."""


class EdgartoolsDisabledError(SecRefusalError):
    """edgartools tried to send while the SEC gate is not installed."""

    reason = "edgartools_disabled"


class GateBypassError(SecRefusalError):
    """An edgartools client was given a proxy or mounts, which would skip the SEC gate."""

    reason = "gate_bypass"


def _disabled(what: str) -> EdgartoolsDisabledError:
    return EdgartoolsDisabledError(f"edgartools HTTP is disabled ({what})")


class _DenyTransport(httpx2.BaseTransport):
    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        raise _disabled(f"request to {request.url.host}")


class _DenyAsyncTransport(httpx2.AsyncBaseTransport):
    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        raise _disabled(f"request to {request.url.host}")


def _deny_transport(
    self: HttpxThrottleCache, bypass_cache: bool, httpx_transport_params: dict[str, Any]
) -> httpx2.BaseTransport:
    return _DenyTransport()


def _deny_async_transport(
    self: HttpxThrottleCache, bypass_cache: bool, httpx_transport_params: dict[str, Any]
) -> httpx2.AsyncBaseTransport:
    return _DenyAsyncTransport()


_DENY_HOOKS = (
    ("_get_transport", _deny_transport),
    ("_get_async_transport", _deny_async_transport),
)


class _DenyAllManager:
    """Stands in for ``edgar.httpclient.HTTP_MGR`` while the gate is not installed."""

    def __getattr__(self, name: str) -> NoReturn:
        raise _disabled(f"HTTP_MGR.{name}")


class _RefuseEdgarImport(importlib.abc.MetaPathFinder):
    """Refuses to import edgartools after a failed configuration."""

    def find_spec(
        self,
        fullname: str,
        path: object = None,
        target: ModuleType | None = None,
    ) -> importlib.machinery.ModuleSpec | None:
        if fullname == "edgar" or fullname.startswith("edgar."):
            raise ImportError("edgartools is disabled: configure_edgartools failed")
        return None


class _RefuseAsync(httpx2.AsyncBaseTransport):
    def __init__(self, gateway: SecGateway[Any]) -> None:
        self._gateway = gateway

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        error = AsyncRequestRefusedError("async SEC requests are not supported")
        self._gateway.ledger.record_refusal("edgartools", error.reason, request.url.host)
        raise error


class GatedThrottleCache(HttpxThrottleCache):
    """edgartools' HTTP manager with every transport replaced by the SEC gate."""

    def __init__(self, gateway: SecGateway[Any], **kwargs: Any) -> None:
        self.gateway = gateway
        super().__init__(**kwargs)

    def _get_httpx_transport_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """Called with the parameters of every client, just before it is built."""
        # httpx2 sends through a client's proxy or mounts instead of its transport. A proxy
        # set by edgar.configure_http or HTTPS_PROXY goes under the gate and is allowed.
        if params.get("proxy") or params.get("mounts"):
            raise GateBypassError("a client-level proxy or mount would bypass the SEC gate")
        return super()._get_httpx_transport_params(params)

    def _get_transport(
        self, bypass_cache: bool, httpx_transport_params: dict[str, Any]
    ) -> httpx2.BaseTransport:
        return self.gateway.transport("edgartools", **httpx_transport_params)

    def _get_async_transport(
        self, bypass_cache: bool, httpx_transport_params: dict[str, Any]
    ) -> httpx2.AsyncBaseTransport:
        return _RefuseAsync(self.gateway)


def configure_edgartools(
    gateway: SecGateway[Any], data_dir: Path, *, documents_dir: Path | None = None
) -> None:
    """Configure identity and data dir, then route all edgartools HTTP through the gate.

    On any failure edgartools is left unable to send (see the module doc).
    """
    # Read before step 1 replaces two of these names on the class.
    missing_hooks = [name for name in _MANAGER_ATTRIBUTES if not hasattr(HttpxThrottleCache, name)]
    for hook, deny in _DENY_HOOKS:  # the private hooks: see the module doc
        setattr(HttpxThrottleCache, hook, deny)
    try:
        _configure(gateway, data_dir, documents_dir, missing_hooks)
    except BaseException:
        _disable_edgartools()
        raise


def _configure(
    gateway: SecGateway[Any],
    data_dir: Path,
    documents_dir: Path | None,
    missing_hooks: list[str],
) -> None:
    if any(name == "edgar" or name.startswith("edgar.") for name in sys.modules):
        raise EdgarIntegrationError("edgar was imported before configure_edgartools")
    for package, expected in EXPECTED_VERSIONS.items():
        found = importlib.metadata.version(package)
        if found != expected:
            raise EdgarIntegrationError(f"{package} {found} is installed; {expected} is pinned")
    data_dir = _prepare_data_dir(data_dir, documents_dir)
    os.environ["EDGAR_IDENTITY"] = gateway.identity.value
    os.environ["EDGAR_LOCAL_DATA_DIR"] = str(data_dir)

    if missing_hooks:
        raise EdgarIntegrationError(
            f"httpxthrottlecache.HttpxThrottleCache no longer has {', '.join(missing_hooks)}"
        )
    fields = {field.name for field in dataclasses.fields(HttpxThrottleCache)}
    if missing := [name for name in _MANAGER_FIELDS if name not in fields]:
        raise EdgarIntegrationError(f"HttpxThrottleCache no longer has {', '.join(missing)}")

    import edgar.httpclient as hc
    from edgar.settings import get_identity

    previous = _install_deny_all(hc)
    _require(hc, _HTTPCLIENT_ATTRIBUTES, "edgar.httpclient")
    if not isinstance(previous, HttpxThrottleCache):
        raise EdgarIntegrationError("edgar.httpclient.HTTP_MGR is not an HttpxThrottleCache")
    gated = GatedThrottleCache(
        gateway,
        httpx_params=dict(previous.httpx_params),
        cache_mode="Disabled",
        rate_limiter_enabled=False,
        user_agent_factory=get_identity,
    )
    hc.HTTP_MGR = gated  # every check has passed
    assert_edgartools_gated(gateway)


def _install_deny_all(hc: ModuleType) -> object:
    """Put the raising stand-in in place of ``HTTP_MGR``; close and return the old one."""
    previous: object = getattr(hc, "HTTP_MGR", None)
    vars(hc)["HTTP_MGR"] = _DenyAllManager()
    if isinstance(previous, HttpxThrottleCache):
        try:
            previous.close()
        except Exception:
            logger.warning("closing edgartools' previous HTTP manager failed", exc_info=True)
    return previous


def _disable_edgartools() -> None:
    """After a failure: edgartools must not send, whatever the caller does next."""
    hc = sys.modules.get("edgar.httpclient")
    if hc is not None:
        _install_deny_all(hc)
    if "edgar" in sys.modules:
        return  # imported already: HTTP_MGR and every other manager refuse to send
    if not any(isinstance(finder, _RefuseEdgarImport) for finder in sys.meta_path):
        sys.meta_path.insert(0, _RefuseEdgarImport())


def assert_edgartools_gated(gateway: SecGateway[Any]) -> None:
    """Fail closed unless edgartools' clients send through this gateway's transport."""
    import edgar.httpclient as hc

    manager = hc.HTTP_MGR
    if not isinstance(manager, GatedThrottleCache) or manager.gateway is not gateway:
        raise EdgarIntegrationError("edgar.httpclient.HTTP_MGR is not the SEC gate")
    # The helpers' **kwargs are untyped in edgartools; reach them through the module.
    module = importlib.import_module("edgar.httpclient")
    for label in ("http_client", "uncached_http_client"):
        helper: Callable[[], AbstractContextManager[httpx2.Client]] = getattr(module, label)
        with helper() as client:
            _require_gated_client(client, gateway, label)


def _require_gated_client(client: httpx2.Client, gateway: SecGateway[Any], label: str) -> None:
    transport = getattr(client, "_transport", None)
    if not isinstance(transport, SecTransport) or transport.gateway is not gateway:
        raise EdgarIntegrationError(f"edgar.httpclient.{label} does not send through the gate")


def _require(owner: object, names: tuple[str, ...], label: str) -> None:
    missing = [name for name in names if not hasattr(owner, name)]
    if missing:
        raise EdgarIntegrationError(f"{label} no longer has {', '.join(missing)}")


def _prepare_data_dir(data_dir: Path, documents_dir: Path | None) -> Path:
    """Resolve, isolate and create edgartools' data dir, and prove it is writable."""
    resolved = data_dir.expanduser().resolve()
    if resolved == (Path.home() / ".edgar").resolve():
        raise EdgarIntegrationError("the edgartools data dir must not be ~/.edgar")
    if documents_dir is not None:
        documents = documents_dir.expanduser().resolve()
        if resolved == documents or documents in resolved.parents or resolved in documents.parents:
            raise EdgarIntegrationError("the edgartools data dir must be apart from documents_dir")
    try:
        resolved.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=resolved, prefix=".write-probe-"):
            pass
    except OSError as exc:
        raise EdgarIntegrationError(f"the edgartools data dir is not writable: {exc}") from exc
    return resolved
