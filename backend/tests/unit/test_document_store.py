"""The content-addressed document store (ADR 0001 6.2; PLAN.md 2.4 "write-once").

Every test uses its own ``tmp_path`` root. Expected hashes are SHA-256 values of fixed
byte strings, checked against ``hashlib`` independently of the store.
"""

from __future__ import annotations

import errno
import hashlib
import multiprocessing
import os
import stat
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from weekly_intel.document_store import (
    CorruptDocumentError,
    DocumentNotFoundError,
    DocumentStore,
    DocumentStoreError,
    HashMismatchError,
    StoredDocument,
)

HELLO = b"hello, filing\n"
HELLO_SHA = hashlib.sha256(HELLO).hexdigest()
EMPTY_SHA = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def test_first_write_stores_the_bytes_under_their_hash(tmp_path: Path) -> None:
    store = DocumentStore(tmp_path)

    stored = store.put(HELLO)

    expected_path = tmp_path / "sha256" / HELLO_SHA[:2] / HELLO_SHA[2:4] / HELLO_SHA
    assert stored == StoredDocument(
        sha256=HELLO_SHA, byte_size=len(HELLO), path=expected_path, created=True
    )
    assert expected_path.read_bytes() == HELLO
    assert store.read(HELLO_SHA) == HELLO


def test_a_stored_document_is_read_only(tmp_path: Path) -> None:
    stored = DocumentStore(tmp_path).put(HELLO)

    assert stat.S_IMODE(stored.path.stat().st_mode) == 0o444


def test_a_duplicate_write_is_idempotent(tmp_path: Path) -> None:
    store = DocumentStore(tmp_path)
    first = store.put(HELLO)
    mtime = first.path.stat().st_mtime_ns

    second = store.put(HELLO)

    assert second == StoredDocument(HELLO_SHA, len(HELLO), first.path, created=False)
    assert first.path.stat().st_mtime_ns == mtime  # not rewritten


def test_the_same_bytes_from_two_source_files_are_stored_once(tmp_path: Path) -> None:
    # Filenames are metadata (filing_document in PostgreSQL); the store never sees them.
    store = DocumentStore(tmp_path)
    a = tmp_path / "in" / "0000000001-25-000001-index.htm"
    b = tmp_path / "in" / "renamed-copy.htm"
    a.parent.mkdir()
    a.write_bytes(HELLO)
    b.write_bytes(HELLO)

    first = store.put_file(a)
    second = store.put_file(b)

    assert (first.created, second.created) == (True, False)
    assert first.path == second.path
    assert list((tmp_path / "sha256").rglob("*")) == [
        tmp_path / "sha256" / HELLO_SHA[:2],
        tmp_path / "sha256" / HELLO_SHA[:2] / HELLO_SHA[2:4],
        first.path,
    ]


def test_an_expected_hash_that_does_not_match_stores_nothing(tmp_path: Path) -> None:
    store = DocumentStore(tmp_path)

    with pytest.raises(HashMismatchError):
        store.put(HELLO, expected_sha256=EMPTY_SHA)

    assert not store.contains(HELLO_SHA)
    assert not store.contains(EMPTY_SHA)
    assert list(tmp_path.rglob("*.tmp")) == []


def test_a_matching_expected_hash_is_accepted(tmp_path: Path) -> None:
    assert DocumentStore(tmp_path).put(HELLO, expected_sha256=HELLO_SHA).created


def corrupt(path: Path, data: bytes) -> None:
    path.chmod(0o644)
    path.write_bytes(data)
    path.chmod(0o444)


@pytest.mark.parametrize(
    "damage",
    [b"hello, filinG\n", b"hello, fil", b""],
    ids=["changed-byte", "truncated", "emptied"],
)
def test_a_corrupted_document_is_detected_on_read_and_never_overwritten(
    tmp_path: Path, damage: bytes
) -> None:
    store = DocumentStore(tmp_path)
    path = store.put(HELLO).path
    corrupt(path, damage)

    with pytest.raises(CorruptDocumentError):
        store.read(HELLO_SHA)
    with pytest.raises(CorruptDocumentError):
        store.verify(HELLO_SHA)
    with pytest.raises(CorruptDocumentError):
        store.put(HELLO)  # the good bytes do not silently replace the damaged file

    assert path.read_bytes() == damage


def test_reading_a_missing_document_raises(tmp_path: Path) -> None:
    with pytest.raises(DocumentNotFoundError):
        DocumentStore(tmp_path).read(HELLO_SHA)


@pytest.mark.parametrize("bad", ["", "abc", HELLO_SHA.upper(), "../" + HELLO_SHA[3:], "g" * 64])
def test_a_malformed_hash_is_refused_before_touching_the_filesystem(
    tmp_path: Path, bad: str
) -> None:
    store = DocumentStore(tmp_path)

    with pytest.raises(ValueError, match="sha256"):
        store.path_for(bad)
    with pytest.raises(ValueError, match="sha256"):
        store.read(bad)


def failing_stream(parts: int) -> Iterator[bytes]:
    for _ in range(parts):
        yield b"x" * 1024
    raise ConnectionError("download interrupted")


def test_an_interrupted_write_leaves_no_document_and_no_temporary_file(tmp_path: Path) -> None:
    store = DocumentStore(tmp_path)

    with pytest.raises(ConnectionError):
        store.put_stream(failing_stream(5))

    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []


def test_a_temporary_file_left_by_a_crash_is_never_taken_for_a_document(tmp_path: Path) -> None:
    store = DocumentStore(tmp_path)
    leftover = tmp_path / "tmp" / ".crashed.tmp"  # what a killed writer leaves behind
    leftover.parent.mkdir()
    leftover.write_bytes(HELLO[:5])

    assert not store.contains(HELLO_SHA)
    assert store.put(HELLO).created
    assert store.read(HELLO_SHA) == HELLO
    assert store.temporary_files() == [leftover]


def test_concurrent_writes_of_identical_content_store_it_once(tmp_path: Path) -> None:
    store = DocumentStore(tmp_path)
    payload = os.urandom(256 * 1024)
    barrier = threading.Barrier(8)
    results: list[StoredDocument] = []
    lock = threading.Lock()

    def writer() -> None:
        barrier.wait()
        stored = store.put(payload)
        with lock:
            results.append(stored)

    threads = [threading.Thread(target=writer) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sum(r.created for r in results) == 1
    assert {r.path for r in results} == {store.path_for(hashlib.sha256(payload).hexdigest())}
    assert store.read(results[0].sha256) == payload
    assert store.temporary_files() == []


def test_an_empty_document_is_a_valid_document(tmp_path: Path) -> None:
    store = DocumentStore(tmp_path)

    stored = store.put(b"")

    assert (stored.sha256, stored.byte_size) == (EMPTY_SHA, 0)
    assert store.read(EMPTY_SHA) == b""


def test_a_large_document_is_streamed_in_chunks(tmp_path: Path) -> None:
    chunk = bytes(range(256)) * 4096  # 1 MiB
    parts = 40
    expected = hashlib.sha256()
    for _ in range(parts):
        expected.update(chunk)

    stored = DocumentStore(tmp_path).put_stream(chunk for _ in range(parts))

    assert (stored.sha256, stored.byte_size) == (expected.hexdigest(), parts * len(chunk))
    assert stored.path.stat().st_size == parts * len(chunk)


def test_verify_checks_the_expected_size_too(tmp_path: Path) -> None:
    store = DocumentStore(tmp_path)
    store.put(HELLO)

    store.verify(HELLO_SHA, byte_size=len(HELLO))
    with pytest.raises(CorruptDocumentError):
        store.verify(HELLO_SHA, byte_size=len(HELLO) + 1)


def _store_in_child(root: str, payload: bytes) -> bool:
    return DocumentStore(Path(root)).put(payload).created


def test_concurrent_writers_in_separate_processes_store_identical_content_once(
    tmp_path: Path,
) -> None:
    payload = os.urandom(64 * 1024)
    with multiprocessing.get_context("spawn").Pool(4) as pool:
        created = pool.starmap(_store_in_child, [(str(tmp_path), payload)] * 4)

    store = DocumentStore(tmp_path)
    assert sum(created) == 1
    assert store.read(hashlib.sha256(payload).hexdigest()) == payload
    assert store.temporary_files() == []


def test_a_first_write_makes_every_new_directory_entry_durable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # After put() returns, the caller records the document in PostgreSQL. A power loss must
    # not then lose a freshly created sha256/ab/cd directory entry, so each one is fsynced.
    synced: list[Path] = []
    monkeypatch.setattr("weekly_intel.document_store._fsync_directory", synced.append)

    stored = DocumentStore(tmp_path).put(HELLO)

    leaf = stored.path.parent
    assert synced == [leaf, leaf.parent, leaf.parent.parent, tmp_path]


def test_a_writer_removes_only_its_own_leftovers(tmp_path: Path) -> None:
    temporary = tmp_path / "tmp"
    temporary.mkdir()
    for name in (".mine~a.tmp", ".mine~b.tmp", ".theirs~a.tmp", ".x.tmp", ".mine~note"):
        (temporary / name).write_bytes(b"half")
    store = DocumentStore(tmp_path, temporary_prefix=".mine~")
    assert store.remove_own_temporary_files() == [".mine~a.tmp", ".mine~b.tmp"]
    assert sorted(p.name for p in temporary.iterdir()) == [".mine~note", ".theirs~a.tmp", ".x.tmp"]


def test_a_writer_without_a_prefix_may_not_remove_anything(tmp_path: Path) -> None:
    with pytest.raises(DocumentStoreError):
        DocumentStore(tmp_path).remove_own_temporary_files()


# --- One copy on disk ---------------------------------------------------------------------------


def _no_copies(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("a copy was written")

    monkeypatch.setattr("weekly_intel.document_store.tempfile.mkstemp", refuse)


def test_a_file_already_stored_is_verified_and_not_copied_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = DocumentStore(tmp_path / "store")
    store.put(HELLO)
    source = tmp_path / "again"
    source.write_bytes(HELLO)
    _no_copies(monkeypatch)

    assert not store.put_file(source, expected_sha256=HELLO_SHA).created


def test_a_read_only_file_is_stored_without_a_second_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = DocumentStore(tmp_path / "one").put(HELLO).path
    _no_copies(monkeypatch)

    stored = DocumentStore(tmp_path / "two").put_file(source, expected_sha256=HELLO_SHA)

    assert stored.created
    assert stored.path.samefile(source)
    source.unlink()  # either name can go; the bytes stay with the other
    assert DocumentStore(tmp_path / "two").read(HELLO_SHA) == HELLO


def test_a_file_someone_can_still_edit_is_copied(tmp_path: Path) -> None:
    source = tmp_path / "draft"
    source.write_bytes(HELLO)

    stored = DocumentStore(tmp_path / "store").put_file(source)
    source.write_bytes(b"edited")

    assert stored.path.read_bytes() == HELLO


def test_a_read_only_symbolic_link_is_followed_to_its_bytes(tmp_path: Path) -> None:
    source = DocumentStore(tmp_path / "one").put(HELLO).path
    (tmp_path / "pointer").symlink_to(source)

    stored = DocumentStore(tmp_path / "two").put_file(tmp_path / "pointer")

    assert not stored.path.is_symlink()
    assert stored.path.read_bytes() == HELLO


def test_a_file_with_other_bytes_than_expected_is_not_stored(tmp_path: Path) -> None:
    source = DocumentStore(tmp_path / "one").put(HELLO).path
    store = DocumentStore(tmp_path / "two")

    with pytest.raises(HashMismatchError):
        store.put_file(source, expected_sha256=EMPTY_SHA)
    store.put(b"")
    with pytest.raises(HashMismatchError):  # also when the expected document is there
        store.put_file(source, expected_sha256=EMPTY_SHA)
    assert not store.contains(HELLO_SHA)


def test_a_stored_document_gets_a_second_name_not_a_second_copy(tmp_path: Path) -> None:
    store = DocumentStore(tmp_path / "store")
    path = store.put(HELLO).path

    store.place(HELLO_SHA, tmp_path / "report.xml")

    assert (tmp_path / "report.xml").samefile(path)
    assert stat.S_IMODE((tmp_path / "report.xml").stat().st_mode) == 0o444
    assert sorted(p.name for p in tmp_path.iterdir()) == ["report.xml", "store"]


def test_where_links_do_not_work_the_bytes_are_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = DocumentStore(tmp_path / "one")
    source = first.put(HELLO).path
    link = os.link

    def other_disk(src: Path, dst: Path, **_: object) -> None:
        if Path(src).suffix != ".tmp":  # the store's own temporary file is on its own disk
            raise OSError(errno.EXDEV, "cross-device link")
        link(src, dst)

    monkeypatch.setattr(os, "link", other_disk)
    first.place(HELLO_SHA, tmp_path / "report.xml")
    stored = DocumentStore(tmp_path / "two").put_file(source)

    assert (tmp_path / "report.xml").read_bytes() == stored.path.read_bytes() == HELLO
    assert not (tmp_path / "report.xml").samefile(source)
    assert not stored.path.samefile(source)


def test_a_damaged_document_is_not_given_a_second_name(tmp_path: Path) -> None:
    store = DocumentStore(tmp_path / "store")
    path = store.put(HELLO).path
    path.chmod(0o644)
    path.write_bytes(b"damaged")

    with pytest.raises(CorruptDocumentError):
        store.place(HELLO_SHA, tmp_path / "report.xml")
    assert [p.name for p in tmp_path.iterdir()] == ["store"]


def test_leftovers_of_killed_writers_are_removed_after_a_day(tmp_path: Path) -> None:
    store = DocumentStore(tmp_path)
    kept = store.put(HELLO).path
    names = [".abcd1234.tmp", ".efgh5678.tmp", ".spike-a-one~abcd1234.tmp", "notes.txt"]
    for name in names:
        (tmp_path / "tmp" / name).write_bytes(b"half")
    old = time.time() - 2 * 86400
    for name in names[1:]:
        os.utime(tmp_path / "tmp" / name, (old, old))
    os.utime(kept, (old, old))

    # The first may still be being written; the third is a run's own, which its journal names.
    assert store.remove_abandoned_temporary_files() == [".efgh5678.tmp"]
    assert sorted(p.name for p in (tmp_path / "tmp").iterdir()) == sorted(
        [names[0], names[2], names[3]]
    )
    assert store.read(HELLO_SHA) == HELLO
