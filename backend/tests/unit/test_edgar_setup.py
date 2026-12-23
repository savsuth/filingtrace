"""edgartools behind the SEC gate (no network, no real SEC).

Each scenario runs in a fresh interpreter, because configure_edgartools must run before
edgar is first imported. Every socket connection is refused and counted, so any network
path that bypasses the gate shows up as a socket attempt.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any, cast

import pytest

from tests.conftest import BACKEND_DIR

PRELUDE = textwrap.dedent(
    f"""
    import json, os, socket, sys
    sys.path.insert(0, {str(BACKEND_DIR / "src")!r})
    SOCKETS = []
    def _refuse(*args, **kwargs):
        SOCKETS.append(repr(args)[:80])
        raise OSError("network blocked by test")
    socket.socket.connect = _refuse
    socket.create_connection = _refuse
    import httpx2
    from pathlib import Path
    from weekly_intel.collect.sec import SecBudget, SecGateway, SecIdentity, UnheldLock
    from weekly_intel.collect.edgar_setup import configure_edgartools, assert_edgartools_gated
    IDENTITY = "weekly-intel-tests ci@weekly-intel.test"
    class Held:
        def assert_held(self): pass
    class Clock:
        now = 100.0
        def __call__(self): return self.now
        def sleep(self, s): self.now += s
    CLOCK = Clock()
    SEEN = []
    def handler(request):
        SEEN.append(str(request.url))
        path = request.url.path
        if path == "/redirect-me":
            return httpx2.Response(301, headers={{"Location": "https://www.sec.gov/after"}})
        if path == "/redirect-away":
            return httpx2.Response(301, headers={{"Location": "https://evil.test/x"}})
        if path == "/throttled":
            return httpx2.Response(429, headers={{"Retry-After": "9"}})
        if path == "/down":
            raise httpx2.ConnectError("refused", request=request)
        if path.startswith("/forbidden"):
            return httpx2.Response(403, text="Access Denied")
        return httpx2.Response(200, text="ok")
    def make_gateway(lock=None):
        return SecGateway(
            SecIdentity.parse(IDENTITY), lock=lock or Held(),
            budget=SecBudget(clock=CLOCK, sleep=CLOCK.sleep),
            inner_factory=lambda **_: httpx2.MockTransport(handler),
        )
    def report(**values):
        values["sockets"] = len(SOCKETS)
        print("RESULT " + json.dumps(values))
    """
)


def run(body: str, tmp_path: Path) -> dict[str, Any]:
    script = PRELUDE + textwrap.dedent(body)
    completed = subprocess.run(  # noqa: S603 - this interpreter with a test script
        [sys.executable, "-I", "-c", script],
        capture_output=True,
        stdin=subprocess.DEVNULL,  # never wait on edgartools' interactive identity prompt
        text=True,
        cwd=tmp_path,
        env={"HOME": str(tmp_path / "home"), "PATH": "/usr/bin:/bin"},
        timeout=120,
        check=False,
    )
    match = re.search(r"^RESULT (.*)$", completed.stdout, re.MULTILINE)
    assert match, f"no result\nstdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
    return cast(dict[str, Any], json.loads(match.group(1)))


def test_configure_sets_identity_and_data_dir_and_installs_the_gate(tmp_path: Path) -> None:
    result = run(
        """
        data = Path("edgar-data")
        gw = make_gateway()
        configure_edgartools(gw, data, documents_dir=Path("documents"))
        import edgar.httpclient as hc
        assert_edgartools_gated(gw)
        report(
            identity_matches=os.environ["EDGAR_IDENTITY"] == IDENTITY,
            data_dir=os.environ["EDGAR_LOCAL_DATA_DIR"] == str(data.resolve()),
            created=sorted(p.name for p in data.iterdir()),
            home_untouched=not Path(os.environ["HOME"], ".edgar").exists(),
            manager=type(hc.HTTP_MGR).__name__,
        )
        """,
        tmp_path,
    )
    assert result == {
        "identity_matches": True,
        "data_dir": True,
        "created": [".migrations", "_tcache"],
        "home_untouched": True,
        "manager": "GatedThrottleCache",
        "sockets": 0,
    }


def test_every_edgartools_request_path_goes_through_the_gate(tmp_path: Path) -> None:
    result = run(
        """
        gw = make_gateway()
        configure_edgartools(gw, Path("edgar-data"))
        import edgar.httpclient as hc
        from edgar import httprequests
        with hc.http_client() as c:
            c.get("https://www.sec.gov/plain")
        with hc.uncached_http_client() as c:
            c.get("https://www.sec.gov/uncached")
        httprequests.get_with_retry("https://www.sec.gov/redirect-me")
        sent = gw.ledger.sent()
        report(sources=sorted({s.source for s in sent}), urls=SEEN, sent=len(sent))
        """,
        tmp_path,
    )
    assert result["sources"] == ["edgartools"]
    assert result["urls"] == [
        "https://www.sec.gov/plain",
        "https://www.sec.gov/uncached",
        "https://www.sec.gov/redirect-me",
        "https://www.sec.gov/after",
    ]
    assert result["sent"] == 4  # every request carried the identity: the gate refuses others
    assert result["sockets"] == 0


def test_a_disallowed_host_is_refused_once_and_never_retried(tmp_path: Path) -> None:
    result = run(
        """
        gw = make_gateway()
        configure_edgartools(gw, Path("edgar-data"))
        from edgar import httprequests
        from weekly_intel.collect.sec import DisallowedHostError
        from edgar.httprequests import should_retry
        try:
            httprequests.get_with_retry("https://evil.test/x")
            raised = None
        except Exception as exc:
            raised = type(exc).__name__
        report(
            raised=raised,
            should_retry=should_retry(DisallowedHostError("https://evil.test/x")),
            refusals=len(gw.ledger.refusals()),
            sent=len(gw.ledger.sent()),
            network=SEEN,
        )
        """,
        tmp_path,
    )
    assert result == {
        "raised": "DisallowedHostError",
        "should_retry": False,
        "refusals": 1,
        "sent": 0,
        "network": [],
        "sockets": 0,
    }


def test_a_redirect_away_from_sec_is_refused_once(tmp_path: Path) -> None:
    result = run(
        """
        gw = make_gateway()
        configure_edgartools(gw, Path("edgar-data"))
        from edgar import httprequests
        try:
            httprequests.get_with_retry("https://www.sec.gov/redirect-away")
            raised = None
        except Exception as exc:
            raised = type(exc).__name__
        report(raised=raised, refusals=len(gw.ledger.refusals()), sent=len(gw.ledger.sent()))
        """,
        tmp_path,
    )
    assert result == {"raised": "DisallowedHostError", "refusals": 1, "sent": 1, "sockets": 0}


def test_a_request_without_the_cross_process_lock_is_refused_once(tmp_path: Path) -> None:
    result = run(
        """
        gw = make_gateway(lock=UnheldLock())
        configure_edgartools(gw, Path("edgar-data"))
        from edgar import httprequests
        try:
            httprequests.get_with_retry("https://www.sec.gov/x")
            raised = None
        except Exception as exc:
            raised = type(exc).__name__
        report(raised=raised, reasons=[r.reason for r in gw.ledger.refusals()],
               sent=len(gw.ledger.sent()), network=SEEN)
        """,
        tmp_path,
    )
    assert result == {
        "raised": "SecLockNotHeldError",
        "reasons": ["lock_not_held"],
        "sent": 0,
        "network": [],
        "sockets": 0,
    }


def test_identity_mismatch_from_edgartools_is_refused_once(tmp_path: Path) -> None:
    result = run(
        """
        gw = make_gateway()
        configure_edgartools(gw, Path("edgar-data"))
        from edgar import httprequests
        try:
            httprequests.get_with_retry(
                "https://www.sec.gov/x", identity="impostor other@weekly-intel.test"
            )
            raised = None
        except Exception as exc:
            raised = type(exc).__name__
        report(raised=raised, reasons=[r.reason for r in gw.ledger.refusals()],
               sent=len(gw.ledger.sent()))
        """,
        tmp_path,
    )
    assert result == {
        "raised": "IdentityMismatchError",
        "reasons": ["identity_mismatch"],
        "sent": 0,
        "sockets": 0,
    }


def test_edgartools_connection_retries_and_429_use_the_shared_budget(tmp_path: Path) -> None:
    result = run(
        """
        import stamina
        stamina.set_testing(True, attempts=3)  # no real waiting between edgartools retries
        gw = make_gateway()
        configure_edgartools(gw, Path("edgar-data"))
        from edgar import httprequests
        errors = []
        for url in ("https://www.sec.gov/down", "https://www.sec.gov/throttled"):
            try:
                httprequests.get_with_retry(url)
            except Exception as exc:
                errors.append(type(exc).__name__)
        throttled_at = CLOCK.now
        with gw.client() as ours:  # our own client after edgartools was throttled
            ours.get("https://www.sec.gov/after-throttle")
        sent = gw.ledger.sent()
        report(
            errors=errors,
            down_attempts=sum(1 for s in sent if s.path == "/down"),
            throttled=[s.status for s in sent if s.path == "/throttled"],
            waited=sent[-1].at - throttled_at >= 9.0 - 1e-9,
            last_source=sent[-1].source,
            spacing_ok=all(b.at - a.at >= 0.2 - 1e-9 for a, b in zip(sent, sent[1:])),
        )
        """,
        tmp_path,
    )
    assert result["errors"] == ["TransportError", "TooManyRequestsError"]
    assert result["down_attempts"] == 3  # each stamina retry is a counted request
    assert result["throttled"] == [429]  # edgartools does not retry 429
    assert result["waited"] is True  # our client waited out edgartools' 429
    assert result["last_source"] == "weekly_intel"
    assert result["spacing_ok"] is True
    assert result["sockets"] == 0


def test_edgartools_does_not_retry_a_403(tmp_path: Path) -> None:
    result = run(
        """
        import stamina
        stamina.set_testing(True, attempts=3)  # retries would be immediate and visible
        gw = make_gateway()
        configure_edgartools(gw, Path("edgar-data"))
        from edgar import httprequests
        outcomes = {}
        for name, call in (
            ("get_with_retry", lambda: httprequests.get_with_retry(
                "https://www.sec.gov/forbidden/a").status_code),
            ("download_text", lambda: httprequests.download_text(
                "https://www.sec.gov/forbidden/b")),
            ("download_json", lambda: httprequests.download_json(
                "https://data.sec.gov/forbidden/c.json")),
        ):
            try:
                outcomes[name] = call()
            except Exception as exc:
                outcomes[name] = type(exc).__name__
        sent = gw.ledger.sent()
        report(
            outcomes=outcomes,
            paths=[s.path for s in sent],
            statuses=[s.status for s in sent],
            gaps=[round(b.at - a.at, 6) for a, b in zip(sent, sent[1:])],
        )
        """,
        tmp_path,
    )
    assert result["outcomes"] == {
        "get_with_retry": 403,  # the 403 response itself reaches the caller
        "download_text": "TransportError",
        "download_json": "TransportError",
    }
    assert result["paths"] == ["/forbidden/a", "/forbidden/b", "/forbidden/c.json"]
    assert result["statuses"] == [403, 403, 403]  # each sent exactly once and recorded
    assert result["gaps"] == [600.0, 600.0]  # each 403 paused the next request
    assert result["sockets"] == 0


def test_a_403_from_edgartools_pauses_our_polite_client(tmp_path: Path) -> None:
    result = run(
        """
        from weekly_intel.collect.http import PoliteClient
        gw = make_gateway()
        configure_edgartools(gw, Path("edgar-data"))
        from edgar import httprequests
        httprequests.get_with_retry("https://www.sec.gov/forbidden")
        with gw.client() as ours:
            status = PoliteClient(ours, sleep=CLOCK.sleep).get("https://www.sec.gov/ok").status_code
        sent = gw.ledger.sent()
        report(status=status, sources=[s.source for s in sent],
               gap=round(sent[1].at - sent[0].at, 6))
        """,
        tmp_path,
    )
    assert result == {
        "status": 200,
        "sources": ["edgartools", "weekly_intel"],
        "gap": 600.0,
        "sockets": 0,
    }


def test_a_403_from_our_polite_client_pauses_edgartools(tmp_path: Path) -> None:
    result = run(
        """
        from weekly_intel.collect.http import PoliteClient
        gw = make_gateway()
        configure_edgartools(gw, Path("edgar-data"))
        from edgar import httprequests
        with gw.client() as ours:
            first = PoliteClient(ours, sleep=CLOCK.sleep).get("https://www.sec.gov/forbidden")
        status = httprequests.get_with_retry("https://www.sec.gov/ok").status_code
        sent = gw.ledger.sent()
        report(first=first.status_code, status=status, sources=[s.source for s in sent],
               gap=round(sent[1].at - sent[0].at, 6))
        """,
        tmp_path,
    )
    assert result == {
        "first": 403,
        "status": 200,
        "sources": ["weekly_intel", "edgartools"],
        "gap": 600.0,
        "sockets": 0,
    }


def test_combined_traffic_shares_one_200_ms_budget(tmp_path: Path) -> None:
    result = run(
        """
        gw = make_gateway()
        configure_edgartools(gw, Path("edgar-data"))
        import edgar.httpclient as hc
        with gw.client() as ours, hc.http_client() as theirs:
            for i in range(5):
                ours.get(f"https://www.sec.gov/ours/{i}")
                theirs.get(f"https://www.sec.gov/theirs/{i}")
        sent = gw.ledger.sent()
        gaps = [round(b.at - a.at, 6) for a, b in zip(sent, sent[1:])]
        report(sources=[s.source for s in sent], min_gap=min(gaps), counts=gw.ledger.counts())
        """,
        tmp_path,
    )
    assert result["sources"] == ["weekly_intel", "edgartools"] * 5
    assert result["min_gap"] >= 0.2
    assert result["counts"] == {"weekly_intel": 5, "edgartools": 5}


def test_a_client_level_proxy_cannot_bypass_the_gate(tmp_path: Path) -> None:
    """httpx2 mounts a client's proxy in front of its transport, so it must be refused."""
    result = run(
        """
        gw = make_gateway()
        configure_edgartools(gw, Path("edgar-data"))
        import edgar.httpclient as hc
        URL, PROXY = "https://www.sec.gov/x", "http://proxy.test:1"
        def attempt(open_client):
            try:
                with open_client() as c:
                    return c.get(URL).status_code
            except Exception as exc:
                return type(exc).__name__
        mounts = {"all://": httpx2.HTTPTransport()}
        outcomes = {
            "proxy": attempt(lambda: hc.uncached_http_client(proxy=PROXY)),
            "mounts": attempt(lambda: hc.uncached_http_client(mounts=mounts)),
        }
        hc.configure_http(proxy=PROXY)  # edgartools' own way: a proxy under the gate
        outcomes["configure_http"] = attempt(hc.http_client)
        hc.HTTP_MGR.close()
        hc.HTTP_MGR.httpx_params["proxy"] = PROXY
        outcomes["params"] = attempt(hc.http_client)
        report(outcomes=outcomes, sent=len(gw.ledger.sent()))
        """,
        tmp_path,
    )
    assert result == {
        "outcomes": {
            "proxy": "GateBypassError",
            "mounts": "GateBypassError",
            "configure_http": 200,
            "params": "GateBypassError",
        },
        "sent": 1,
        "sockets": 0,
    }


def test_async_requests_are_refused(tmp_path: Path) -> None:
    result = run(
        """
        import asyncio
        gw = make_gateway()
        configure_edgartools(gw, Path("edgar-data"))
        import edgar.httpclient as hc
        from edgar import httprequests
        async def fetch():
            async with hc.async_http_client() as client:  # edgartools' own async client path
                return await httprequests.get_with_retry_async(client, "https://www.sec.gov/x")
        try:
            asyncio.run(fetch())
            raised = None
        except Exception as exc:
            raised = type(exc).__name__
        report(raised=raised, reasons=[r.reason for r in gw.ledger.refusals()],
               sent=len(gw.ledger.sent()))
        """,
        tmp_path,
    )
    assert result == {
        "raised": "AsyncRequestRefusedError",
        "reasons": ["async_refused"],
        "sent": 0,
        "sockets": 0,
    }


def test_refuses_when_edgar_was_imported_first(tmp_path: Path) -> None:
    result = run(
        """
        import edgar
        try:
            configure_edgartools(make_gateway(), Path("edgar-data"))
            raised = None
        except Exception as exc:
            raised = type(exc).__name__
        report(raised=raised)
        """,
        tmp_path,
    )
    assert result["raised"] == "EdgarIntegrationError"


@pytest.mark.parametrize(
    ("package", "version"),
    [("httpxthrottlecache", "0.8.0"), ("edgartools", "6.7.0")],
)
def test_refuses_an_unexpected_package_version(tmp_path: Path, package: str, version: str) -> None:
    result = run(
        f"""
        import importlib.metadata as md
        real = md.version
        md.version = lambda name: {version!r} if name == {package!r} else real(name)
        try:
            configure_edgartools(make_gateway(), Path("edgar-data"))
            raised = None
        except Exception as exc:
            raised = type(exc).__name__ + ": " + str(exc)
        report(raised=raised, edgar_loaded="edgar" in sys.modules)
        """,
        tmp_path,
    )
    assert result["raised"].startswith("EdgarIntegrationError")
    assert package in result["raised"]
    assert result["edgar_loaded"] is False


def test_refuses_when_the_private_transport_hook_is_gone(tmp_path: Path) -> None:
    result = run(
        """
        import httpxthrottlecache
        del httpxthrottlecache.HttpxThrottleCache._get_transport
        try:
            configure_edgartools(make_gateway(), Path("edgar-data"))
            raised = None
        except Exception as exc:
            raised = type(exc).__name__
        report(raised=raised)
        """,
        tmp_path,
    )
    assert result["raised"] == "EdgarIntegrationError"


def test_gate_check_fails_closed_if_http_mgr_is_replaced_later(tmp_path: Path) -> None:
    result = run(
        """
        gw = make_gateway()
        configure_edgartools(gw, Path("edgar-data"))
        import edgar.httpclient as hc
        hc.HTTP_MGR = hc.get_http_mgr(cache_enabled=False)
        try:
            assert_edgartools_gated(gw)
            raised = None
        except Exception as exc:
            raised = type(exc).__name__
        report(raised=raised)
        """,
        tmp_path,
    )
    assert result["raised"] == "EdgarIntegrationError"


# Every path edgartools could send by, tried after configure_edgartools has failed.
PROBE_AFTER_FAILURE = """
URL = "https://www.sec.gov/x"
outcomes = {}
try:
    import edgar.httpclient as hc
    from edgar import httprequests
except ImportError:
    outcomes["import"] = "ImportError"
else:
    import asyncio

    def plain():
        with hc.http_client() as c:
            c.get(URL)

    def uncached():
        with hc.uncached_http_client() as c:
            c.get(URL)

    def retrying():
        httprequests.get_with_retry(URL)

    def new_manager():  # a manager built afterwards, e.g. by edgar.httpclient.get_http_mgr
        with hc.get_http_mgr(cache_enabled=False).http_client() as c:
            c.get(URL)

    def asynchronous():
        async def fetch():
            async with hc.async_http_client() as c:
                await c.get(URL)
        asyncio.run(fetch())

    for name, call in (("plain", plain), ("uncached", uncached), ("retrying", retrying),
                       ("new_manager", new_manager), ("async", asynchronous)):
        try:
            call()
            outcomes[name] = "sent"
        except Exception as exc:
            outcomes[name] = type(exc).__name__
report(raised=raised, outcomes=outcomes, seen=SEEN)
"""
DISABLED = "EdgartoolsDisabledError"
BEFORE_IMPORT = {"import": "ImportError"}
AFTER_IMPORT = dict.fromkeys(("plain", "uncached", "retrying", "new_manager", "async"), DISABLED)


@pytest.mark.parametrize(
    ("setup", "data_dir", "outcomes"),
    [
        pytest.param(
            "os.environ['EDGAR_IDENTITY'] = IDENTITY\nimport edgar",
            "edgar-data",
            AFTER_IMPORT,
            id="edgar-imported-first",
        ),
        pytest.param(
            "import importlib.metadata as md\n"
            "real = md.version\n"
            "md.version = lambda n: '0.8.0' if n == 'httpxthrottlecache' else real(n)",
            "edgar-data",
            BEFORE_IMPORT,
            id="package-version",
        ),
        pytest.param(
            "os.makedirs('ro', exist_ok=True); os.chmod('ro', 0o500)",
            "ro",
            BEFORE_IMPORT,
            id="data-dir",
        ),
        pytest.param(
            "import httpxthrottlecache\ndel httpxthrottlecache.HttpxThrottleCache._get_transport",
            "edgar-data",
            BEFORE_IMPORT,
            id="transport-hook",
        ),
        pytest.param(
            "import weekly_intel.collect.edgar_setup as es\n"
            "es._HTTPCLIENT_ATTRIBUTES += ('renamed_in_a_later_version',)",
            "edgar-data",
            AFTER_IMPORT,
            id="edgar-httpclient-check",
        ),
        pytest.param(
            "import weekly_intel.collect.edgar_setup as es\n"
            "def bypassed(*args):\n"
            "    raise es.EdgarIntegrationError('a helper does not use the gate')\n"
            "es._require_gated_client = bypassed",
            "edgar-data",
            AFTER_IMPORT,
            id="final-gate-check",
        ),
    ],
)
def test_a_failed_configuration_leaves_edgartools_unable_to_send(
    tmp_path: Path, setup: str, data_dir: str, outcomes: dict[str, str]
) -> None:
    body = (
        setup
        + "\ntry:\n"
        + f"    configure_edgartools(make_gateway(), Path({data_dir!r}))\n"
        + "    raised = None\n"
        + "except Exception as exc:  # the caller catches it and carries on\n"
        + "    raised = type(exc).__name__\n"
        + PROBE_AFTER_FAILURE
    )
    result = run(body, tmp_path)
    assert result == {
        "raised": "EdgarIntegrationError",
        "outcomes": outcomes,
        "seen": [],
        "sockets": 0,
    }


def test_a_manager_built_after_configuration_cannot_send(tmp_path: Path) -> None:
    result = run(
        """
        gw = make_gateway()
        configure_edgartools(gw, Path("edgar-data"))
        import edgar.httpclient as hc
        try:
            with hc.get_http_mgr(cache_enabled=False).http_client() as c:
                c.get("https://www.sec.gov/x")
            raised = None
        except Exception as exc:
            raised = type(exc).__name__
        report(raised=raised, seen=SEEN, sent=len(gw.ledger.sent()))
        """,
        tmp_path,
    )
    assert result == {"raised": DISABLED, "seen": [], "sent": 0, "sockets": 0}


@pytest.mark.parametrize(
    ("setup", "data_dir"),
    [
        ("os.makedirs('ro', exist_ok=True); os.chmod('ro', 0o500)", "ro"),
        ("", "documents"),
        ("", "documents/edgar"),
        ("", "HOME/.edgar"),
    ],
)
def test_data_dir_must_be_writable_and_isolated(tmp_path: Path, setup: str, data_dir: str) -> None:
    result = run(
        f"""
        {setup}
        target = {data_dir!r}.replace("HOME", os.environ["HOME"])
        try:
            configure_edgartools(make_gateway(), Path(target), documents_dir=Path("documents"))
            raised = None
        except Exception as exc:
            raised = type(exc).__name__
        report(raised=raised, edgar_loaded="edgar" in sys.modules)
        """,
        tmp_path,
    )
    assert result == {"raised": "EdgarIntegrationError", "edgar_loaded": False, "sockets": 0}


SYNTHETIC_INSTANCE = """<?xml version="1.0" encoding="UTF-8"?>
<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
  xmlns:us-gaap="http://fasb.org/us-gaap/2024" xmlns:iso4217="http://www.xbrl.org/2003/iso4217"
  xmlns:dei="http://xbrl.sec.gov/dei/2024">
  <xbrli:context id="c1"><xbrli:entity>
    <xbrli:identifier scheme="http://www.sec.gov/CIK">0000000001</xbrli:identifier>
  </xbrli:entity><xbrli:period><xbrli:startDate>2025-01-01</xbrli:startDate>
  <xbrli:endDate>2025-03-31</xbrli:endDate></xbrli:period></xbrli:context>
  <xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
  <us-gaap:Revenues contextRef="c1" unitRef="usd" decimals="-6">1000000000</us-gaap:Revenues>
</xbrli:xbrl>
"""


def test_offline_parsing_of_a_stored_instance_works_with_the_cache_disabled(
    tmp_path: Path,
) -> None:
    (tmp_path / "instance.xml").write_text(SYNTHETIC_INSTANCE, encoding="utf-8")
    result = run(
        """
        gw = make_gateway()
        configure_edgartools(gw, Path("edgar-data"))
        import edgar.httpclient as hc
        from edgar.xbrl import XBRL
        xbrl = XBRL.from_files(instance_file=Path("instance.xml"))
        facts = xbrl.facts.to_dataframe()
        revenue = facts[facts["concept"].str.contains("Revenues")]
        report(
            cache_mode=str(hc.HTTP_MGR.cache_mode),
            values=sorted(set(revenue["value"].astype(str))),
            sent=len(gw.ledger.sent()),
            refusals=len(gw.ledger.refusals()),
            outside_data_dir=sorted(
                p.name for p in Path(".").iterdir()
                if p.name not in ("edgar-data", "instance.xml", "home")
            ),
        )
        """,
        tmp_path,
    )
    assert result == {
        "cache_mode": "Disabled",
        "values": ["1000000000"],
        "sent": 0,
        "refusals": 0,
        "outside_data_dir": [],
        "sockets": 0,
    }


# Static scan: network paths inside edgartools and httpxthrottlecache that could bypass
# HTTP_MGR. The expected set is pinned with the versions; a change fails this test.
NETWORK_PRIMITIVE = re.compile(
    r"httpx2?\.(?:Client|AsyncClient|HTTPTransport|AsyncHTTPTransport)\(|"
    r"(?<![\w.])(?:AsyncClient|Client|HTTPTransport|AsyncHTTPTransport)\(|"
    r"class \w+\(httpx2?\.(?:HTTPTransport|AsyncHTTPTransport)\)|urlopen\(|"
    r"urllib\.request|requests\.(?:get|post|Session)|socket\.create_connection|"
    r"http\.client|aiohttp|import primp"
)
# Each site was read by hand for edgartools 6.6.0 and httpxthrottlecache 0.7.0.
EXPECTED_NETWORK_SITES = {
    # uncached_http_client builds its client from HTTP_MGR._get_transport: the gate.
    "edgar/httpclient.py",
    # SSL diagnostics open raw sockets to sec.gov. edgar exposes them only as a lazy
    # attribute (edgar.diagnose_ssl), loaded on first use; weekly-intel never uses it.
    "edgar/diagnose_ssl/checks.py",
    # HttpxThrottleCache: builds clients and the transports that _get_transport and
    # _get_async_transport return; GatedThrottleCache overrides both.
    "httpxthrottlecache/httpxclientmanager.py",
    # RateLimitingTransport subclasses HTTPTransport; built only in _get_transport.
    "httpxthrottlecache/ratelimiter.py",
    # CachingTransport falls back to HTTPTransport(); built only in _get_transport.
    "httpxthrottlecache/filecache/transport.py",
    # The primp backend; chosen only in _get_transport.
    "httpxthrottlecache/primp_transport.py",
}


def site_packages() -> Path:
    import httpxthrottlecache

    return Path(httpxthrottlecache.__file__).parent.parent


def test_no_unexpected_direct_network_paths_in_edgartools() -> None:
    root = site_packages()
    found: set[str] = set()
    for package in ("edgar", "httpxthrottlecache"):
        for path in (root / package).rglob("*.py"):
            if NETWORK_PRIMITIVE.search(path.read_text(encoding="utf-8", errors="replace")):
                found.add(path.relative_to(root).as_posix())
    assert found == EXPECTED_NETWORK_SITES
