"""Real mode, offline: authorization, campaign, budget and pause, through the runner.

``OfflineReal`` is ``RealSec`` with a mock in place of the network and the database lock.
Everything else is the real path: the authorization file, the plan hash, the SEC ledger,
the campaign and the identity rules. No test here can reach a network.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.conftest import REPO_DIR
from tests.spike_a_helpers import (
    AUTHORIZED_AT,
    REAL_IDENTITY,
    OfflineReal,
    authorization,
    host,
    run_dir,
    sec,
    snapshot_of,
)
from weekly_intel.cli import build_parser, main
from weekly_intel.collect.campaign import POLICY_LIMIT, SecLedger
from weekly_intel.collect.sec import IdentityError
from weekly_intel.ingest.bridge import BridgeError, read_collection, write_packages
from weekly_intel.spike_a import authorization as authorization_module
from weekly_intel.spike_a import cli as spike_cli
from weekly_intel.spike_a.authorization import (
    AuthorizationError,
    load_authorization,
    plan_hash,
    template,
)
from weekly_intel.spike_a.mock_sec import CORPUS_AS_OF, STAGE_2_AS_OF, answer, synthetic_corpus
from weekly_intel.spike_a.report import verdict
from weekly_intel.spike_a.runner import (
    MOCK_LEDGER_ID,
    RUNNER_VERSION,
    RunRefusedError,
    RunView,
    describe_primary,
    describe_supplement,
    inspect_run,
    report_run,
    resume_run,
    start_run,
    start_supplement,
)
from weekly_intel.spike_a.scope import SPIKE_A, Scope

pytestmark = pytest.mark.usefixtures("no_network")

NVIDIA = replace(SPIKE_A, companies=(SPIKE_A.company("NVDA"),))
NVIDIA_REQUESTS = 2 + 16 * 4 + 2 * 4  # its lists, four per filing, more for the latest two
CAMPAIGN = "spike-a-test-2026"
LATER = synthetic_corpus(as_of=STAGE_2_AS_OF)


@pytest.fixture(autouse=True)
def nothing_real_is_built(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("a network transport was built in an offline test")

    monkeypatch.setattr(httpx2, "HTTPTransport", refuse)


class Setup:
    """A root for real runs, an SEC ledger, and the documents the mock serves."""

    def __init__(self, base: Path, documents: dict[str, bytes] | None = None) -> None:
        self.root = base / "root"
        self.root.mkdir(mode=0o700)  # a real root is made by a person, never by the runner
        self.ledger_dir = base / "sec"
        self.files = base / "authorizations"
        self.files.mkdir()
        SecLedger.create(self.ledger_dir, ledger_id="test-real-ledger")
        self.mock = sec(documents=documents)
        self.real = OfflineReal(self.mock, self.ledger_dir)

    @property
    def ledger(self) -> SecLedger:
        return SecLedger(self.ledger_dir)

    def plan(self, scope: Scope = NVIDIA, campaign: str = CAMPAIGN) -> dict[str, Any]:
        return describe_primary(self.real, self.ledger, campaign, CORPUS_AS_OF, scope)

    def authorize(self, plan: dict[str, Any], name: str = "a.json", **changes: Any) -> Path:
        return authorization(self.files, plan, name, **changes)

    def start(self, path: Path | None, **kwargs: Any) -> RunView:
        options: dict[str, Any] = {
            "scope": NVIDIA,
            "identity": REAL_IDENTITY,
            "run_id": "one",
            "campaign": CAMPAIGN,
            "authorization": path,
            "host": host(),
            **kwargs,
        }
        return start_run(self.root, self.real, **options)

    def nothing_happened(self) -> None:
        assert self.mock.seen == []
        assert not (self.root / "runs" / "one").exists()


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


def test_a_valid_authorization_runs_the_real_path_offline(setup: Setup) -> None:
    view = setup.start(setup.authorize(setup.plan()))
    assert view.state == "completed"
    assert view.record.header["mode"] == "real"
    assert view.record.header["plan_hash"] == plan_hash(setup.plan())
    assert [a["authorization_id"] for a in view.record.authorizations] == ["test-a-0001"]
    campaign = setup.ledger.state.campaigns[CAMPAIGN]
    assert campaign.attempts == len(setup.mock.seen) == view.record.attempts == NVIDIA_REQUESTS
    report = (view.run_dir / "outputs-001" / "report.md").read_text()
    assert "SYNTHETIC" not in report.split("\n")[2]
    assert "authorized run" in report


# The authorization file -------------------------------------------------------------------


def edit(path: Path, change: Callable[[dict[str, Any]], None]) -> Path:
    document = json.loads(path.read_text())
    change(document)
    path.write_text(json.dumps(document))
    return path


def setting(key: str, value: Any) -> Callable[[dict[str, Any]], None]:
    return lambda document: document.update({key: value})


def removing(key: str) -> Callable[[dict[str, Any]], None]:
    return lambda document: document.pop(key)


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (setting("permit_real_execution", False), "permit_real_execution"),
        (setting("permit_real_execution", "true"), "permit_real_execution"),
        (setting("permit_real_execution", 1), "permit_real_execution"),
        (setting("format", "weekly-intel/sec-authorization/2"), "format"),
        (removing("plan_hash"), "plan_hash"),
        (removing("expires_at"), "expires_at"),
        (setting("extra", "field"), "extra"),
        (setting("created_at", "2026-12-20"), "time zone"),
        (setting("created_at", "yesterday"), "created_at"),
        (setting("expires_at", "2026-12-19T00:00:00+00:00"), "expires before"),
        (setting("expires_at", "2026-12-20T12:00:00+00:00"), "expired"),
        (setting("created_at", "2026-12-23T00:00:00+00:00"), "in the future"),
        (setting("expires_at", "2027-01-20T00:00:00+00:00"), "seven days"),
        (setting("plan_hash", "0" * 64), "plan_hash differs"),
        (setting("campaign_id", "another-campaign"), "campaign_id"),
        (setting("role", "supplemental"), "role"),
        (setting("ledger_id", "another-ledger"), "ledger_id"),
        (
            setting(
                "companies",
                [{"ticker": "NVDA", "cik": "0001045810"}, {"ticker": "MSFT", "cik": "0000789019"}],
            ),
            "companies",
        ),
        (setting("forms", ["10-K", "10-Q", "10-K/A", "10-Q/A", "8-K"]), "forms"),
        (setting("forms", ["10-K"]), "forms"),
        (setting("window", {"quarters": 20, "cutoff": "2026-12-01"}), "window"),
        (setting("window", {"quarters": 16, "cutoff": "2026-11-30"}), "window"),
        (setting("hosts", ["data.sec.gov", "www.sec.gov", "efts.sec.gov"]), "hosts"),
        (setting("methods", ["GET", "POST"]), "methods"),
        (
            setting(
                "parent",
                {
                    "run_id": "x",
                    "completed_by_event": 1,
                    "event_hash": "0",
                    "as_of": "2026-12-01",
                    "runner_version": "x",
                },
            ),
            "parent",
        ),
        (setting("max_requests", POLICY_LIMIT + 1), "max_requests"),
        (setting("max_requests", 0), "max_requests"),
        (setting("authorization_id", "has a space"), "authorization_id"),
        (setting("authorization_id", "someone@example.com"), "authorization_id"),
    ],
)
def test_an_authorization_that_does_not_fit_refuses_before_anything(
    setup: Setup, change: Callable[[dict[str, Any]], None], why: str
) -> None:
    path = edit(setup.authorize(setup.plan()), change)
    with pytest.raises(AuthorizationError, match=why):
        setup.start(path)
    setup.nothing_happened()


@pytest.mark.parametrize(
    "content",
    [b"", b"{", b"[]", b"null", b'{"format": "x", "format": "y"}', b"\xff\xfe", b"{} trailing"],
)
def test_a_file_that_is_not_strict_json_refuses(setup: Setup, content: bytes) -> None:
    path = setup.files / "bad.json"
    path.write_bytes(content)
    path.chmod(0o600)
    with pytest.raises(AuthorizationError):
        setup.start(path)
    setup.nothing_happened()


def test_a_repeated_field_cannot_smuggle_a_second_value(setup: Setup) -> None:
    good = setup.authorize(setup.plan())
    text = good.read_text().replace(
        '"permit_real_execution": true',
        '"permit_real_execution": false, "permit_real_execution": true',
    )
    good.write_text(text)
    with pytest.raises(AuthorizationError, match="twice"):
        setup.start(good)
    setup.nothing_happened()


def test_the_file_must_be_private_plain_and_small(setup: Setup) -> None:
    good = setup.authorize(setup.plan())
    good.chmod(0o666)
    with pytest.raises(AuthorizationError, match="writable by others"):
        setup.start(good)
    good.chmod(0o600)
    link = setup.files / "link.json"
    link.symlink_to(good)
    with pytest.raises(AuthorizationError, match="plain file"):
        setup.start(link)
    big = setup.authorize(setup.plan(), "big.json", padding="x" * 70_000)
    with pytest.raises(AuthorizationError, match="too large"):
        setup.start(big)
    with pytest.raises(AuthorizationError, match="no authorization"):
        setup.start(setup.files / "missing.json")
    setup.nothing_happened()


def test_a_real_run_needs_an_authorization_and_a_mock_run_takes_none(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    with pytest.raises(RunRefusedError, match="needs an authorization"):
        setup.start(None)
    setup.nothing_happened()
    path = setup.authorize(setup.plan())
    with pytest.raises(RunRefusedError, match="takes no authorization"):
        start_run(tmp_path / "mock", sec(), scope=NVIDIA, authorization=path, host=host())


def test_the_example_authorizes_nothing_even_if_one_field_is_changed(setup: Setup) -> None:
    example = REPO_DIR / "docs" / "spikes" / "spike-a-authorization.example.json"
    copy = setup.files / "example.json"
    copy.write_bytes(example.read_bytes())
    copy.chmod(0o600)
    with pytest.raises(AuthorizationError, match="permit_real_execution"):
        setup.start(copy)
    edit(copy, setting("permit_real_execution", True))
    with pytest.raises(AuthorizationError) as raised:
        setup.start(copy)
    for field in ("authorization_id", "campaign_id", "plan_hash", "max_requests"):
        assert field in str(raised.value)
    setup.nothing_happened()


def test_a_mock_plan_cannot_be_authorized(setup: Setup) -> None:
    plan = describe_primary(sec(), setup.ledger, CAMPAIGN, CORPUS_AS_OF, NVIDIA)
    assert plan["ledger_genesis"] is None  # a mock plan is bound to no real ledger
    path = setup.authorize(plan)
    with pytest.raises(AuthorizationError, match="ledger_genesis"):
        load_authorization(path, plan, now=AUTHORIZED_AT + timedelta(hours=1))
    pretend = {**setup.plan(), "mode": "mock"}  # even with a real ledger's genesis
    path = setup.authorize(pretend, "pretend.json")
    with pytest.raises(AuthorizationError, match="only a real run"):
        load_authorization(path, pretend, now=AUTHORIZED_AT + timedelta(hours=1))


def test_the_template_authorizes_nothing(setup: Setup) -> None:
    plan = setup.plan()
    path = setup.files / "template.json"
    path.write_text(json.dumps(template(plan)))
    path.chmod(0o600)
    with pytest.raises(AuthorizationError, match="permit_real_execution"):
        load_authorization(path, plan, now=datetime.now(UTC))


def test_an_authorization_for_stage_1_does_not_authorize_stage_2(setup: Setup) -> None:
    first = setup.authorize(setup.plan())
    assert setup.start(first).state == "completed"
    later = OfflineReal(sec(documents=LATER), setup.ledger_dir)
    plan = describe_supplement(setup.root, later, setup.ledger, "one", STAGE_2_AS_OF)
    while_valid = AUTHORIZED_AT + timedelta(days=1)
    with pytest.raises(AuthorizationError, match=r"parent, role, target, window"):
        load_authorization(first, plan, now=while_valid)
    with pytest.raises(AuthorizationError):  # and at stage 2's own time it has expired too
        start_supplement(
            setup.root,
            "one",
            later,
            as_of=STAGE_2_AS_OF,
            identity=REAL_IDENTITY,
            run_id="two",
            authorization=first,
            host=host(start=datetime(2027, 4, 2, tzinfo=UTC)),
        )
    assert later.mock.seen == []


def test_a_changed_planner_invalidates_the_authorization(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = setup.authorize(setup.plan())
    monkeypatch.setattr(authorization_module, "planner_fingerprint", lambda: "0" * 64)
    with pytest.raises(AuthorizationError, match="plan_hash differs"):
        setup.start(path)
    setup.nothing_happened()


def test_a_test_address_is_refused_for_real_requests(setup: Setup) -> None:
    with pytest.raises(IdentityError, match="test address"):
        setup.start(setup.authorize(setup.plan()), identity="tester ci@weekly-intel.test")
    setup.nothing_happened()


def test_a_revoked_or_reused_authorization_refuses(setup: Setup) -> None:
    path = setup.authorize(setup.plan())
    setup.ledger.revoke("test-a-0001")
    with pytest.raises(RunRefusedError, match="authorization_refused"):
        setup.start(path)
    assert setup.mock.seen == []


# Resume -----------------------------------------------------------------------------------


def interrupted(setup: Setup) -> Path:
    setup.mock.intercept = _interrupt_once()
    with pytest.raises(KeyboardInterrupt):
        setup.start(setup.authorize(setup.plan()))
    setup.mock.intercept = None
    return run_dir(setup.root, "one")


def _interrupt_once() -> Any:
    state = {"done": False}

    def intercept(request: httpx2.Request) -> httpx2.Response | None:
        if "index.json" in str(request.url) and not state["done"]:
            state["done"] = True
            raise KeyboardInterrupt
        return None

    return intercept


def test_resume_needs_the_authorization_again_and_checks_it(setup: Setup) -> None:
    directory = interrupted(setup)
    later = host(start=datetime(2026, 12, 22, tzinfo=UTC))
    with pytest.raises(RunRefusedError, match="needs an authorization"):
        resume_run(directory, setup.real, identity=REAL_IDENTITY, host=later)
    expired = host(start=AUTHORIZED_AT + timedelta(days=6))
    with pytest.raises(AuthorizationError, match="expired"):
        resume_run(
            directory,
            setup.real,
            identity=REAL_IDENTITY,
            authorization=setup.files / "a.json",
            host=expired,
        )
    other = setup.authorize(setup.plan(campaign="other-campaign-x"), "b.json")
    with pytest.raises(AuthorizationError, match="campaign_id"):
        resume_run(directory, setup.real, identity=REAL_IDENTITY, authorization=other, host=later)
    renewed = setup.authorize(setup.plan(), "c.json")
    view = resume_run(
        directory, setup.real, identity=REAL_IDENTITY, authorization=renewed, host=later
    )
    assert view.state == "completed"
    assert [a["authorization_id"] for a in view.record.authorizations] == [
        "test-a-0001",
        "test-c-0001",
    ]
    assert view.record.attempts == len(setup.mock.seen)


def test_resume_refuses_a_changed_plan(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = interrupted(setup)
    monkeypatch.setattr(authorization_module, "planner_fingerprint", lambda: "1" * 64)
    with pytest.raises(RunRefusedError, match="no longer the one"):
        resume_run(
            directory,
            setup.real,
            identity=REAL_IDENTITY,
            authorization=setup.files / "a.json",
            host=host(),
        )


def test_a_real_run_cannot_be_resumed_as_mock_or_the_other_way(setup: Setup) -> None:
    directory = interrupted(setup)
    with pytest.raises(RunRefusedError, match="another runner version or mode"):
        resume_run(directory, sec(), host=host())
    mock_root = setup.root.parent / "mock"
    with pytest.raises(KeyboardInterrupt):
        start_run(
            mock_root,
            sec({"index.json": [KeyboardInterrupt()]}),
            scope=NVIDIA,
            run_id="m",
            host=host(),
        )
    with pytest.raises(RunRefusedError, match="another runner version or mode"):
        resume_run(
            run_dir(mock_root, "m"),
            setup.real,
            identity=REAL_IDENTITY,
            authorization=setup.files / "a.json",
            host=host(),
        )


def test_a_root_never_mixes_mock_and_real_runs(setup: Setup) -> None:
    assert setup.start(setup.authorize(setup.plan())).state == "completed"
    with pytest.raises(RunRefusedError, match="another mode"):
        start_run(setup.root, sec(), scope=NVIDIA, run_id="m", host=host())


# The campaign -----------------------------------------------------------------------------


def test_one_campaign_has_one_primary_run_whatever_its_id(setup: Setup) -> None:
    assert setup.start(setup.authorize(setup.plan())).state == "completed"
    again = setup.authorize(setup.plan(), "again.json")
    with pytest.raises(RunRefusedError, match="exists"):
        setup.start(again, run_id="another-id")
    assert not (setup.root / "runs" / "another-id").exists()  # refused before anything
    (setup.root.parent / "elsewhere").mkdir(mode=0o700)
    with pytest.raises(RunRefusedError, match="exists"):
        start_run(
            setup.root.parent / "elsewhere",
            setup.real,
            scope=NVIDIA,
            identity=REAL_IDENTITY,
            run_id="one",
            campaign=CAMPAIGN,
            authorization=again,
            host=host(),
        )


def stage_2(setup: Setup, max_requests: int = POLICY_LIMIT, **kwargs: Any) -> RunView:
    later = OfflineReal(sec(documents=LATER), setup.ledger_dir)
    day = datetime(2027, 4, 2, tzinfo=UTC)
    plan = describe_supplement(setup.root, later, setup.ledger, "one", STAGE_2_AS_OF)
    path = authorization(
        setup.files,
        plan,
        "stage-2.json",
        created_at=(day - timedelta(days=1)).isoformat(),
        expires_at=(day + timedelta(days=2)).isoformat(),
        max_requests=max_requests,
    )
    options: dict[str, Any] = {
        "as_of": STAGE_2_AS_OF,
        "identity": REAL_IDENTITY,
        "run_id": "two",
        "authorization": path,
        "host": host(start=day),
        **kwargs,
    }
    later.runs_held = ()
    view = start_supplement(setup.root, "one", later, **options)
    assert later.runs_held == (options["run_id"], "one")  # its own run, then stage 1's
    setup.mock = later.mock
    return view


def test_both_stages_share_one_budget_of_600(setup: Setup) -> None:
    assert setup.start(setup.authorize(setup.plan())).state == "completed"
    two = stage_2(setup)
    assert two.state == "completed"
    campaign = setup.ledger.state.campaigns[CAMPAIGN]
    assert campaign.attempts == NVIDIA_REQUESTS + 3
    assert campaign.limit == POLICY_LIMIT
    assert set(campaign.runs) == {"one", "two"}


def test_a_lower_limit_holds_for_every_later_run(setup: Setup) -> None:
    path = setup.authorize(setup.plan(), max_requests=NVIDIA_REQUESTS + 1)
    assert setup.start(path).state == "completed"
    two = stage_2(setup)  # its own authorization allows 600: the campaign's limit stays
    assert (two.state, two.record.stop_reason) == ("stopped", "request_budget")
    assert setup.ledger.state.campaigns[CAMPAIGN].attempts == NVIDIA_REQUESTS + 1
    assert len(setup.mock.seen) == 1


def test_stage_2_is_tied_to_stage_1_of_its_own_campaign(setup: Setup) -> None:
    assert setup.start(setup.authorize(setup.plan())).state == "completed"
    with pytest.raises(AuthorizationError):  # stage 1's plan is not stage 2's
        stage_2(setup, authorization=setup.files / "a.json")
    assert stage_2(setup).state == "completed"


def test_a_supplemental_run_cannot_widen_its_parent(setup: Setup) -> None:
    assert setup.start(setup.authorize(setup.plan())).state == "completed"
    later = OfflineReal(sec(documents=LATER), setup.ledger_dir)
    plan = describe_supplement(setup.root, later, setup.ledger, "one", STAGE_2_AS_OF)
    assert plan["companies"] == [{"ticker": "NVDA", "cik": "0001045810"}]
    assert plan["parent"]["run_id"] == "one"
    assert plan["campaign_id"] == CAMPAIGN
    assert plan["window"]["quarters"] == 16


def test_journal_and_ledger_must_agree(tmp_path: Path) -> None:
    """A ledger set back (an old backup restored) cannot give a run a fresh budget."""
    mock_root = tmp_path / "mock"
    SecLedger.create(mock_root / "ledger", ledger_id=MOCK_LEDGER_ID)
    backup = snapshot_of(mock_root / "ledger")  # taken before the run joined
    with pytest.raises(KeyboardInterrupt):
        start_run(
            mock_root,
            sec({"index.json": [KeyboardInterrupt()]}),
            scope=NVIDIA,
            run_id="m",
            host=host(),
        )
    for name, data in backup.items():
        (mock_root / "ledger" / name).write_bytes(data)
    offline = sec()
    with pytest.raises(RunRefusedError, match="disagree"):
        resume_run(run_dir(mock_root, "m"), offline, host=host())
    assert offline.seen == []


def test_a_replaced_mock_ledger_disagrees_with_the_journal(tmp_path: Path) -> None:
    mock_root = tmp_path / "mock"
    with pytest.raises(KeyboardInterrupt):
        start_run(
            mock_root,
            sec({"index.json": [KeyboardInterrupt()]}),
            scope=NVIDIA,
            run_id="m",
            host=host(),
        )
    for name in os.listdir(mock_root / "ledger"):
        (mock_root / "ledger" / name).unlink()
    (mock_root / "ledger").rmdir()  # a new, empty mock ledger will be made
    offline = sec()
    with pytest.raises(RunRefusedError, match="disagree"):
        resume_run(run_dir(mock_root, "m"), offline, host=host())
    assert offline.seen == []


def test_a_ledger_recreated_with_the_same_id_is_not_the_authorized_one(setup: Setup) -> None:
    """Its genesis differs, so no authorization written for the old one covers it."""
    plan = setup.plan()
    path = setup.authorize(plan)
    for name in os.listdir(setup.ledger_dir):
        (setup.ledger_dir / name).unlink()
    SecLedger.create(setup.ledger_dir, ledger_id="test-real-ledger")
    assert setup.plan()["ledger_id"] == plan["ledger_id"]
    assert setup.plan()["ledger_genesis"] != plan["ledger_genesis"]
    with pytest.raises(AuthorizationError, match="ledger_genesis"):
        setup.start(path)
    setup.nothing_happened()


def test_a_real_run_never_creates_a_ledger(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    plan = setup.plan()
    path = setup.authorize(plan)
    for name in os.listdir(setup.ledger_dir):
        (setup.ledger_dir / name).unlink()
    with pytest.raises(Exception, match="ledger_missing"):
        setup.start(path)
    assert not (setup.ledger_dir / "ledger.jsonl").exists()
    setup.nothing_happened()


def test_stage_1_stays_byte_identical_after_a_real_stage_2(setup: Setup) -> None:
    one = setup.start(setup.authorize(setup.plan()))
    before = snapshot_of(one.run_dir)
    stage_2(setup)
    assert snapshot_of(one.run_dir) == before
    later = host(start=datetime(2027, 6, 1, tzinfo=UTC))
    again = report_run(one.run_dir, host=later, sec=setup.real)
    assert snapshot_of(again) == snapshot_of(one.run_dir / "outputs-001")


def test_a_new_run_waits_out_a_pause_left_by_an_earlier_one(tmp_path: Path) -> None:
    root = tmp_path / "mock"
    stopped = start_run(
        root, sec({"companyfacts": [httpx2_403()]}), scope=NVIDIA, run_id="a", host=host()
    )
    assert stopped.record.stop_reason == "http_403"
    second = sec()
    start_run(root, second, scope=NVIDIA, run_id="b", host=host())
    assert second.clock.slept >= 600


def httpx2_403() -> httpx2.Response:
    return answer(403, b"no")


def test_inspecting_and_describing_send_nothing(setup: Setup) -> None:
    one = setup.start(setup.authorize(setup.plan()))
    seen = list(setup.mock.seen)
    inspect_run(one.run_dir)
    report_run(one.run_dir, host=host(), sec=setup.real)
    describe_primary(setup.real, setup.ledger, CAMPAIGN, CORPUS_AS_OF)
    assert setup.mock.seen == seen


def test_the_plan_hash_is_stable_and_covers_every_term(setup: Setup) -> None:
    plan = setup.plan()
    assert plan_hash(plan) == plan_hash(json.loads(json.dumps(plan)))
    for key in plan:
        changed = {**plan, key: "changed"}
        assert plan_hash(changed) != plan_hash(plan), key
    encoded = json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()
    assert hashlib.sha256(encoded).hexdigest() == plan_hash(plan)


def test_resume_after_revocation_is_refused(setup: Setup) -> None:
    directory = interrupted(setup)
    setup.ledger.revoke("test-a-0001")
    seen = len(setup.mock.seen)
    with pytest.raises(RunRefusedError, match="authorization_refused"):
        resume_run(
            directory,
            setup.real,
            identity=REAL_IDENTITY,
            authorization=setup.files / "a.json",
            host=host(start=datetime(2026, 12, 22, tzinfo=UTC)),
        )
    assert len(setup.mock.seen) == seen


def test_a_changed_stage_1_history_invalidates_the_stage_2_authorization(setup: Setup) -> None:
    from weekly_intel.spike_a.journal import Journal

    one = setup.start(setup.authorize(setup.plan()))
    later = OfflineReal(sec(documents=LATER), setup.ledger_dir)
    plan = describe_supplement(setup.root, later, setup.ledger, "one", STAGE_2_AS_OF)
    day = datetime(2027, 4, 2, tzinfo=UTC)
    path = authorization(
        setup.files,
        plan,
        "stage-2.json",
        created_at=(day - timedelta(days=1)).isoformat(),
        expires_at=(day + timedelta(days=2)).isoformat(),
    )
    lines = (one.run_dir / "journal.jsonl").read_text().splitlines()
    history = [json.loads(line) for line in lines]
    (one.run_dir / "journal.jsonl").unlink()
    times = iter([datetime.fromisoformat(e["at"]) for e in history])
    journal = Journal(one.run_dir, lambda: next(times))
    for event in history:  # the same history with one answer's headers altered
        if event["event"] == "response" and event["data"]["headers"]:
            event["data"]["headers"] = {}
        journal.append(event["event"], **event["data"])
    with pytest.raises(AuthorizationError, match="does not match the plan: parent"):
        start_supplement(
            setup.root,
            "one",
            later,
            as_of=STAGE_2_AS_OF,
            identity=REAL_IDENTITY,
            run_id="two",
            authorization=path,
            host=host(start=day),
        )
    assert later.mock.seen == []


# What the documents say --------------------------------------------------------------------------

SPIKES = REPO_DIR / "docs" / "spikes"


def test_the_printed_plan_and_its_filled_in_template_start_the_run(
    setup: Setup, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The way the documents describe, by the command itself, without anything retyped."""
    monkeypatch.setenv("WI_CONFIG_DIR", str(REPO_DIR / "config"))
    monkeypatch.setattr(spike_cli, "_installation_ledger", lambda: (setup.real, setup.ledger))
    command = ["describe-plan", "--campaign", CAMPAIGN, "--as-of", str(CORPUS_AS_OF)]
    assert main(["spike-a", *command]) == 0
    shown, _, printed = capsys.readouterr().out.partition("A template for the authorization.")
    found = json.loads(shown)
    assert found["plan"] == setup.plan(SPIKE_A)
    assert found["plan_hash"] == plan_hash(found["plan"])
    assert found["plan"]["runner_version"] == RUNNER_VERSION
    assert found["plan"]["limits"]["campaign_requests"] == POLICY_LIMIT == 600
    document = json.loads(printed.partition("\n")[2])
    assert document["plan_hash"] == found["plan_hash"]
    changed = {
        "authorization_id": "test-printed-0001",
        "permit_real_execution": True,
        "max_requests": 600,
        "created_at": AUTHORIZED_AT.isoformat(),
        "expires_at": (AUTHORIZED_AT + timedelta(days=5)).isoformat(),
    }
    path = setup.files / "printed.json"
    path.write_text(json.dumps({**document, **changed}))
    path.chmod(0o600)
    assert setup.start(path, scope=SPIKE_A).state == "completed"


def test_the_example_has_the_fields_and_the_fixed_terms_of_the_format(setup: Setup) -> None:
    example = json.loads((SPIKES / "spike-a-authorization.example.json").read_text())
    real = template(setup.plan(SPIKE_A))
    assert example.keys() == real.keys()
    for name in ("format", "permit_real_execution", "role", "forms", "parent", "hosts", "methods"):
        assert example[name] == real[name]
    assert example["target"] is real["target"] is None
    assert example["window"]["quarters"] == real["window"]["quarters"]
    assert example["max_requests"] == real["max_requests"]


def test_the_documents_name_this_runner_and_commands_that_exist() -> None:
    text = {
        name: (SPIKES / name).read_text() for name in ("real-execution.md", "spike-a-execution.md")
    }
    assert f"now `{RUNNER_VERSION}`" in text["real-execution.md"]
    values = {"ID": "abcdefgh", "RUN": "one", "DATE": "2026-12-23", "FILE": "a.json", "PATH": "/x"}
    commands = {c for t in text.values() for c in re.findall(r"`wi (spike-a [^`]+)`", t)}
    assert len(commands) > 10
    for command in commands:
        words = [values.get(w, w) for w in re.sub(r"[\[\]]", "", command).split()]
        if words[-1] in ("describe-plan", "report", "resume", "revoke", "supplement"):
            words += ["one", "--as-of", "2026-12-23"][words[-1] == "describe-plan" :]
            words = words[:3] if words[1] != "describe-plan" else words
        build_parser().parse_args(words)  # exits if there is no such command or option


# A closed campaign -------------------------------------------------------------------------------


@pytest.mark.parametrize("ending", ["budget", "403", "failed", "interrupted"])
def test_an_unfinished_campaign_never_passes_for_a_whole_one(setup: Setup, ending: str) -> None:
    """The bridge and stage 2 refuse it, and what it shows says so. Budget and 403 close it."""
    closed = ending in ("budget", "403")
    changes: dict[str, Any] = {"max_requests": NVIDIA_REQUESTS - 1} if ending == "budget" else {}
    path = setup.authorize(setup.plan(), **changes)
    faults: dict[str, Any] = {
        "budget": None,
        "403": answer(403, b"no"),
        "failed": answer(400),
        "interrupted": KeyboardInterrupt(),
    }
    if faults[ending] is not None:
        queue = [faults[ending]]

        def trouble(request: httpx2.Request) -> httpx2.Response | None:
            if not str(request.url).endswith("_htm.xml") or not queue:
                return None
            fault = queue.pop()
            if isinstance(fault, BaseException):
                raise fault
            return fault

        setup.mock.intercept = trouble
    if ending == "interrupted":
        with pytest.raises(KeyboardInterrupt):
            setup.start(path)
    else:
        setup.start(path)
    view = inspect_run(setup.root / "runs" / "one")
    assert view.record.resumable is not closed
    assert verdict(view.record).startswith("CLOSED INCOMPLETE" if closed else "UNFINISHED")
    if ending == "budget":  # what the campaign allows is known before the large files
        assert not any(url.endswith("_htm.xml") for url in setup.mock.seen)
    collection = read_collection(view.run_dir)
    assert collection.refusal == f"the run is {view.state}, not completed"
    out = setup.files / "packages"
    with pytest.raises(BridgeError, match="is not packaged"):
        write_packages(collection, out)
    assert not out.exists()
    later = OfflineReal(sec(documents=LATER), setup.ledger_dir)
    with pytest.raises(RunRefusedError, match="complete"):
        describe_supplement(setup.root, later, setup.ledger, "one", STAGE_2_AS_OF)
    again = setup.authorize(setup.plan(), "again.json")
    sent = len(setup.mock.seen)
    with pytest.raises(RunRefusedError):  # one campaign has one primary run, closed or not
        setup.start(again, run_id="two")
    assert len(setup.mock.seen) == sent
    if not closed:
        setup.mock.intercept = None
        view = resume_run(
            view.run_dir, setup.real, identity=REAL_IDENTITY, authorization=path, host=host()
        )
        assert verdict(view.record).startswith("COMPLETE")
        assert read_collection(view.run_dir).refusal is None


# The amended collection scope (2026-12-23) ------------------------------------------------------


@pytest.mark.parametrize("version", ["spike-a-runner/4", "spike-a-runner/5"])
def test_an_authorization_for_an_earlier_runner_is_refused(setup: Setup, version: str) -> None:
    """The same requests, in another order and with another way to stop: another plan."""
    before = {**setup.plan(), "runner_version": version, "planner_sha256": "0" * 64}
    with pytest.raises(AuthorizationError, match="plan_hash differs"):
        setup.start(setup.authorize(before))
    setup.nothing_happened()


def test_an_authorization_for_the_plan_before_the_amendment_is_refused(setup: Setup) -> None:
    """It allowed the linkbases of the latest reports only. The amended plan needs its own."""
    now = setup.plan()
    before = {
        **now,
        "resources": [
            *(r for r in now["resources"] if not r.startswith("R6")),
            "R6 the linkbases and FilingSummary.xml of the latest 10-K and 10-Q",
        ],
        "runner_version": "spike-a-runner/3",
        "planner_sha256": "0" * 64,
    }
    assert plan_hash(before) != plan_hash(now)
    with pytest.raises(AuthorizationError, match="plan_hash differs"):
        setup.start(setup.authorize(before))
    setup.nothing_happened()
    assert setup.start(setup.authorize(now, "new.json")).state == "completed"


def test_the_planner_is_everything_the_walk_is_made_of() -> None:
    """Found by following the imports, so a new module cannot be forgotten."""
    source = Path(authorization_module.__file__).parents[2]
    todo, found = [source / "weekly_intel" / "spike_a" / "walk.py"], set[Path]()
    while todo:
        path = todo.pop()
        if path in found:
            continue
        found.add(path)
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
                files = (source / f"{n.replace('.', '/')}.py" for n in names)
                todo += [f for f in files if f.exists()]
    package = source / "weekly_intel" / "spike_a"
    planner = {(package / name).resolve() for name in authorization_module.PLANNER}
    # The universe only confirms the scope's companies. It decides on no request.
    assert found - planner == {source / "weekly_intel" / "universe.py"}
    assert planner <= found


@pytest.mark.parametrize("name", authorization_module.PLANNER)
def test_every_file_that_decides_on_requests_is_part_of_the_plan(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = authorization_module.planner_fingerprint()
    read = Path.read_bytes
    target = Path(name).name

    def changed(path: Path) -> bytes:
        return read(path) + (b"#" if path.name == target else b"")

    monkeypatch.setattr(Path, "read_bytes", changed)
    assert authorization_module.planner_fingerprint() != before
