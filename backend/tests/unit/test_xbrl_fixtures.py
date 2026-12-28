"""The offline XBRL fixture set: its manifest, provenance rules and contents.

No test here needs SEC connectivity. The edgartools test runs in a fresh interpreter with
every socket refused and counted (the harness from test_edgar_setup.py).
"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import pytest

from tests.unit.test_edgar_setup import run
from tests.xbrl_fixtures import (
    FIXTURES_DIR,
    SYNTHETIC_BANNER,
    Fixture,
    FixtureManifestError,
    inventory,
    load_manifest,
)

MANIFEST = load_manifest()
WELL_FORMED = [f for f in MANIFEST if f.inventory.get("well_formed", True)]


def test_every_fixture_file_is_listed_once_and_pinned_by_hash() -> None:
    listed = sorted(f.path for f in MANIFEST)
    on_disk = sorted(p for p in FIXTURES_DIR.rglob("*.xml"))

    assert listed == on_disk
    assert len({f.id for f in MANIFEST}) == len(MANIFEST)


def test_the_set_covers_valid_duplicate_dimensional_malformed_and_unsupported_cases() -> None:
    outcomes = {f.expected.outcome for f in MANIFEST}
    ids = {f.id for f in MANIFEST}

    assert outcomes == {"accepted", "rejected_fact", "failed_extraction"}
    assert {"basic", "dimensions", "duplicates_consistent", "malformed", "typed_member"} <= ids


@pytest.mark.parametrize("fixture", WELL_FORMED, ids=lambda f: f.id)
def test_the_hand_counted_inventory_matches_the_file(fixture: Fixture) -> None:
    assert inventory(fixture.path) == fixture.inventory


def test_the_malformed_fixture_is_rejected_by_a_strict_parser() -> None:
    malformed = next(f for f in MANIFEST if f.id == "malformed")

    with pytest.raises(FixtureManifestError, match="not well-formed"):
        inventory(malformed.path)


def test_a_doctype_is_refused_by_the_inventory(tmp_path: Path) -> None:
    path = tmp_path / "doctype.xml"
    path.write_text('<?xml version="1.0"?>\n<!DOCTYPE x [<!ENTITY e "boom">]>\n<x>&e;</x>\n')

    with pytest.raises(FixtureManifestError, match="DOCTYPE"):
        inventory(path)


# ---- The provenance rules, checked on copies of the real manifest. ----


def copy_tree(tmp_path: Path) -> Path:
    root = tmp_path / "xbrl"
    shutil.copytree(FIXTURES_DIR, root)
    return root


def edit_manifest(root: Path, old: str, new: str) -> None:
    manifest = root / "manifest.yaml"
    text = manifest.read_text(encoding="utf-8")
    assert old in text
    manifest.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_a_changed_fixture_fails_its_hash_pin(tmp_path: Path) -> None:
    root = copy_tree(tmp_path)
    basic = root / "synthetic" / "basic.xml"
    basic.write_text(basic.read_text(encoding="utf-8").replace("900000000", "900000001"))

    with pytest.raises(FixtureManifestError, match="sha256"):
        load_manifest(root)


def test_an_unlisted_fixture_file_is_refused(tmp_path: Path) -> None:
    root = copy_tree(tmp_path)
    (root / "synthetic" / "stray.xml").write_text("<x/>")

    with pytest.raises(FixtureManifestError, match="not listed"):
        load_manifest(root)


def test_a_synthetic_fixture_must_carry_the_banner(tmp_path: Path) -> None:
    root = copy_tree(tmp_path)
    basic = root / "synthetic" / "basic.xml"
    basic.write_text(basic.read_text(encoding="utf-8").replace(SYNTHETIC_BANNER, "<!-- -->"))
    digest = hashlib.sha256(basic.read_bytes()).hexdigest()
    old = next(f.sha256 for f in load_manifest() if f.id == "basic")
    edit_manifest(root, old, digest)

    with pytest.raises(FixtureManifestError, match="banner"):
        load_manifest(root)


def test_a_fixture_claiming_sec_provenance_needs_its_source(tmp_path: Path) -> None:
    root = copy_tree(tmp_path)
    edit_manifest(
        root,
        "file: synthetic/basic.xml\n    provenance: synthetic",
        "file: synthetic/basic.xml\n    provenance: sec",
    )

    with pytest.raises(FixtureManifestError, match="sec"):
        load_manifest(root)


def test_an_unknown_expected_outcome_is_refused(tmp_path: Path) -> None:
    root = copy_tree(tmp_path)
    edit_manifest(root, "outcome: accepted", "outcome: probably_fine")

    with pytest.raises(FixtureManifestError, match="outcome"):
        load_manifest(root)


# ---- What edgartools does with these files offline (characterisation). ----


def test_edgartools_parses_the_fixtures_offline_but_does_not_enforce_the_adr_rules(
    tmp_path: Path,
) -> None:
    """Pins edgartools 6.6.0 behaviour on synthetic input, with zero network.

    These behaviours are why the extractor reads instances itself and uses edgartools only
    for linkbases and labels (ADR 0001 D2): its facts table divides fractions, converts
    precision to decimals, recovers malformed XML, keeps every duplicate, merges scenario
    and typed members into ordinary dimension columns, and drops a repeated axis.
    """
    result = run(
        f"""
        gw = make_gateway()
        configure_edgartools(gw, Path("edgar-data"))
        from edgar.xbrl import XBRL
        out = {{}}
        for p in sorted(Path({str(FIXTURES_DIR / "synthetic")!r}).glob("*.xml")):
            df = XBRL.from_files(instance_file=p).facts.to_dataframe()
            out[p.stem] = dict(
                n=len(df),
                dims=sorted(c for c in df.columns if c.startswith("dim_")),
                values=[str(v) for v in df["value"]],
                decimals=[str(v) for v in df["decimals"]],
                ends=[str(v) for v in df["period_end"]] if "period_end" in df else None,
            )
        report(out=out, sent=len(gw.ledger.sent()), refusals=len(gw.ledger.refusals()))
        """,
        tmp_path,
    )
    out = result["out"]

    assert (result["sockets"], result["sent"], result["refusals"]) == (0, 0, 0)
    assert set(out) == {f.id for f in MANIFEST if f.provenance == "synthetic"}
    # Lexical values survive as strings, so the extractor could read them...
    assert "0.45" in out["basic"]["values"]
    # ...but none of the ADR rules is enforced:
    assert out["fraction"]["values"][1].startswith("0.33333333")  # 1/3 divided (D38 forbids)
    assert out["fraction"]["decimals"][1] == "INF"
    assert out["precision"]["decimals"] == ["-6"]  # precision="4" silently became decimals
    assert out["malformed"]["n"] == 1  # not well-formed, yet parsed
    assert out["duplicates_consistent"]["n"] == 3  # every duplicate kept
    assert out["duplicates_inconsistent"]["n"] == 2  # an inconsistent pair is not reported
    assert out["scenario"]["dims"] == ["dim_syn_PlanAxis"]  # scenario looks like segment
    assert out["typed_member"]["dims"] == ["dim_syn_ContractIdAxis"]  # typed looks explicit
    assert out["repeated_dimension"]["dims"] == ["dim_us-gaap_StatementBusinessSegmentsAxis"]
    assert out["datetime_period"]["ends"] == ["2025-03-30"]  # T00:00:00 read as the day before
    assert out["forever"]["ends"] is None  # no period_end column at all
    # A non-dimensional segment child vanishes: the fact looks like a consolidated total.
    assert out["segment_content"]["dims"] == []
    assert out["tuple"]["n"] == 1  # a fact inside a tuple is reported like any other
    accepted_anyway = (
        "wrong_scheme",
        "two_schema_refs",
        "excess_digits",
        "float_lexical",
        "unbound_prefix",
    )
    for fixture_id in accepted_anyway:
        assert out[fixture_id]["n"] == 1, fixture_id
