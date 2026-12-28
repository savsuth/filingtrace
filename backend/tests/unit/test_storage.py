"""What the application keeps on disk: measured by component, held against limits, over time."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from tests.spike_a_helpers import snapshot_of
from weekly_intel import storage
from weekly_intel.cli import main
from weekly_intel.document_store import DocumentStore
from weekly_intel.product_cli import watch_storage
from weekly_intel.settings import Settings, StorageLimits, load_settings
from weekly_intel.storage import GIB, DatabaseUsage, Report

NOBODY = "postgresql+psycopg://nobody@127.0.0.1:1/none"  # nothing listens on port 1
DAY = date(2026, 12, 28)


def _settings(root: Path, limits: str = "") -> Settings:
    return load_settings(
        {
            "WI_DATABASE_URL": NOBODY,
            "WI_DATA": str(root),
            "WI_DOCUMENTS_DIR": str(root / "documents"),
            "WI_TAXONOMIES_DIR": str(root / "taxonomies"),
            "WI_EDGAR_DATA_DIR": str(root / "edgar"),
            "WI_SEC_STATE_DIR": str(root / "sec"),
            "WI_STORAGE_LIMITS": limits,
        }
    )


def _write(path: Path, size: int) -> int:
    """A file of ``size`` bytes; returns what it takes on disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path.stat().st_blocks * 512


def _report(usage: dict[str, int | None], free: int = 100 * GIB, limits: str = "") -> Report:
    values = StorageLimits.model_validate(limits)
    filled = {**dict.fromkeys(storage.COMPONENTS, 0), **usage}
    return Report(DAY, Path("/data"), filled, {}, (0, 0), None, free, values)


def test_every_file_is_counted_once_under_what_it_is(tmp_path: Path) -> None:
    root = tmp_path / "data"
    collected = DocumentStore(root / "spike-a" / "documents")
    one = collected.put(b"a" * 50_000).path
    package = root / "packages" / "0001045810" / "0001045810-26-000101"
    package.mkdir(parents=True)
    collected.place(one.name, package / "a.xml")
    DocumentStore(root / "documents").put_file(package / "a.xml")
    expected = {
        "taxonomies": _write(root / "taxonomies" / "files" / "t.xsd", 9_000),
        "packages": _write(package / "filing.json", 300),
        "cache": _write(root / "edgar" / "e.pickle", 20_000),
        "records": _write(root / "spike-a" / "runs" / "r" / "journal.jsonl", 5_000)
        + _write(root / "sec" / "ledger.jsonl", 100),
        "temporary": _write(root / "documents" / "tmp" / ".abcd1234.tmp", 10_000)
        + _write(package / ".b.xml.partial", 10_000),
    }

    report = storage.measure(_settings(root), None, DAY)

    assert report.usage == {
        **expected,
        "documents": one.stat().st_blocks * 512,
        "database": None,
    }
    assert report.files["documents"] == 1  # three names, one file
    assert report.duplicates == (0, 0)
    assert report.total == sum(expected.values()) + one.stat().st_blocks * 512


def test_documents_stored_twice_are_pointed_out(tmp_path: Path) -> None:
    DocumentStore(tmp_path / "spike-a" / "documents").put(b"a" * 50_000)
    copy = DocumentStore(tmp_path / "documents").put(b"a" * 50_000).path

    report = storage.measure(_settings(tmp_path), None, DAY)

    assert report.duplicates == (1, copy.stat().st_blocks * 512)
    assert "1 document is stored more than once" in storage.render(report, [])


def test_measuring_changes_nothing(tmp_path: Path) -> None:
    DocumentStore(tmp_path / "documents").put(b"filing")
    before = snapshot_of(tmp_path)

    storage.render(storage.measure(_settings(tmp_path), None, DAY), [])

    assert snapshot_of(tmp_path) == before


def test_a_component_is_named_before_and_after_it_reaches_its_limit() -> None:
    limits = "total=10,documents=4,database=3"
    assert storage.warnings(_report({"documents": 3 * GIB}, limits=limits)) == []
    assert storage.warnings(_report({"documents": int(3.4 * GIB)}, limits=limits)) == [
        "documents use 3.4 GiB of the 4.0 GiB planned for them (85%)"
    ]
    assert storage.warnings(_report({"documents": 5 * GIB}, limits=limits)) == [
        "documents use 5.0 GiB, over the 4.0 GiB planned for them"
    ]


def test_the_total_names_its_largest_part() -> None:
    usage: dict[str, int | None] = {"documents": 3 * GIB, "database": 6 * GIB}
    found = storage.warnings(_report(usage, limits="total=10,documents=9,database=9"))
    assert found == ["Weekly Intel uses 9.0 GiB of its 10.0 GiB (90%); most of it is database"]


def test_low_disk_says_whether_weekly_intel_is_the_cause() -> None:
    [elsewhere] = storage.warnings(_report({"documents": GIB}, free=4 * GIB))
    assert elsewhere == (
        "4.0 GiB of disk is free, less than 25.0 GiB; no collection can start below 20.0 GiB. "
        "Weekly Intel holds 1.0 GiB, so other programs took most of the space"
    )
    [own] = storage.warnings(
        _report({"documents": 30 * GIB}, free=24 * GIB, limits="total=100,documents=100")
    )
    assert own == (
        "24.0 GiB of disk is free, less than 25.0 GiB. "
        "Weekly Intel holds 30.0 GiB, most of it documents"
    )


def test_limits_can_be_set_and_mistakes_are_refused(tmp_path: Path) -> None:
    limits = _settings(tmp_path, "documents=2.5, free=30").storage_limits
    assert (limits.documents, limits.free, limits.total) == (2.5, 30, 10)
    for wrong in ("document=2", "documents", "documents=-1", "documents=lots"):
        with pytest.raises(ValidationError):
            _settings(tmp_path, wrong)


def test_one_sample_a_day_shows_the_growth(tmp_path: Path) -> None:
    path = tmp_path / storage.HISTORY
    for day, size in (
        (date(2026, 11, 1), 10),
        (date(2026, 12, 21), 20),
        (DAY, 25),
        (DAY, 30),  # measured again: the day keeps its last sample
    ):
        report = _report({"documents": size * 2**20, "database": None})
        storage.record(path, replace(report, day=day))

    history = storage.read_history(path)
    assert [s.day.isoformat() for s in history] == ["2026-11-01", "2026-12-21", "2026-12-28"]
    text = storage.render(_report({"documents": 30 * 2**20, "database": GIB}), history)
    assert "since 2026-12-21: +10.0 MiB (documents +10.0 MiB)" in text
    assert "since 2026-11-01: +20.0 MiB (documents +20.0 MiB)" in text


def test_a_damaged_history_is_kept_and_reported(tmp_path: Path) -> None:
    path = tmp_path / storage.HISTORY
    path.write_text("not json\n")
    with pytest.raises(storage.HistoryError, match="storage-history"):
        storage.record(path, _report({}))
    assert path.read_text() == "not json\n"


def test_the_database_is_broken_down() -> None:
    report = _report({"database": 90 * 2**20})
    detail = DatabaseUsage(50 * 2**20, 8 * 2**20, 20 * 2**20, 40 * 2**20, (("fact", 2**20),))
    text = storage.render(replace(report, database=detail), [])
    assert "tables 8.0 MiB, indexes 20.0 MiB, write-ahead log 40.0 MiB" in text
    assert "fact 1.0 MiB" in text


@pytest.fixture
def command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "data"
    root.mkdir()
    for name, value in {
        "WI_DATABASE_URL": NOBODY,
        "WI_DATA": str(root),
        "WI_DOCUMENTS_DIR": str(root / "documents"),
        "WI_TAXONOMIES_DIR": str(root / "taxonomies"),
        "WI_EDGAR_DATA_DIR": str(root / "edgar"),
        "WI_SEC_STATE_DIR": str(root / "sec"),
    }.items():
        monkeypatch.setenv(name, value)

    def disk_usage(path: Path) -> SimpleNamespace:
        return SimpleNamespace(total=2**40, used=0, free=2**40)

    monkeypatch.setattr("weekly_intel.storage.shutil.disk_usage", disk_usage)
    return root


def test_the_command_reports_without_a_database(
    command: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    DocumentStore(command / "documents").put(b"filing")

    assert main(["storage"]) == 0

    out = capsys.readouterr().out
    assert "documents" in out
    assert "not measured: the database does not answer" in out
    [line] = (command / storage.HISTORY).read_text().splitlines()
    assert json.loads(line)["usage"]["database"] is None


def test_a_command_that_stores_warns_when_a_limit_is_near(
    command: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tmp_path / "download" / "a.xsd", 900_000)
    monkeypatch.setenv("WI_STORAGE_LIMITS", "taxonomies=0.001")
    add = ["taxonomy", "add", "--from", str(tmp_path / "download"), "--base-url"]

    assert main([*add, "https://taxonomy.example/2026"]) == 0

    assert "storage: taxonomies use" in capsys.readouterr().err
    assert (command / storage.HISTORY).exists()


def test_without_a_data_directory_nothing_is_created(
    command: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WI_DATA", str(command / "absent"))
    assert main(["storage"]) == 0
    assert "growth is not recorded" in capsys.readouterr().out
    assert list(command.iterdir()) == []


def test_a_wrong_setting_does_not_show_the_password(
    command: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WI_DATABASE_URL", "postgresql://user:secret@127.0.0.1/none")
    watch_storage()
    err = capsys.readouterr().err
    assert err == "storage was not measured: a WI_ setting is missing or not valid\n"
