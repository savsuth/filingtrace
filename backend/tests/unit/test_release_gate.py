"""``docs/release-gate.md`` and the documented commands, held against the repository.

The gate is a claim about the product. A row may say "passed" only with tests that exist, and
the open rows are checked against what is actually configured, so that the document cannot get
ahead of the work, nor stay behind it unnoticed.
"""

from __future__ import annotations

import ast
import json
import re
import shlex
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from tests.conftest import REPO_DIR
from weekly_intel.cli import build_parser
from weekly_intel.extract import facts
from weekly_intel.validate.config import load_rules

GATE = REPO_DIR / "docs" / "release-gate.md"
SECTIONS = {
    "Offline-tested and passed": "passed",
    "Synthetic-tested only": "synthetic",
    "Awaiting real source data": "source data",
    "Awaiting independent human review": "review",
    "Blocked by external configuration": "configuration",
    "Not implemented": "not implemented",
}
COMMAND_DOCS = (
    "docs/first-campaign.md",
    "docs/first-company-validation.md",
    "docs/validation.md",
)


@dataclass(frozen=True)
class Row:
    status: str
    id: str
    text: str


def rows() -> list[Row]:
    found: list[Row] = []
    status = None
    for line in GATE.read_text("utf-8").splitlines():
        if line.startswith("## "):
            status = SECTIONS.get(line.removeprefix("## "))
        elif status and (match := re.match(r"\| ([A-Z]\d+) \| (.+) \|$", line)):
            found.append(Row(status, match[1], match[2]))
    return found


def section(status: str) -> dict[str, str]:
    return {r.id: r.text for r in rows() if r.status == status}


def _tests_in(path: Path) -> set[str]:
    tree = ast.parse(path.read_text("utf-8"))
    return {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}


def test_every_status_has_rows_and_every_row_its_own_id() -> None:
    found = rows()
    assert {r.status for r in found} == set(SECTIONS.values())
    assert len({r.id for r in found}) == len(found)


def test_what_is_called_tested_names_tests_that_exist() -> None:
    for row in rows():
        named = re.findall(r"`((?:unit|integration)/test_\w+\.py)(?:::(\w+))?`", row.text)
        if row.status in ("passed", "synthetic"):
            assert named, f"{row.id} names no test"
        for file, test in named:
            path = REPO_DIR / "backend" / "tests" / file
            assert path.is_file(), f"{row.id}: {file}"
            assert not test or test in _tests_in(path), f"{row.id}: {test}"


def test_nothing_is_called_ready_or_validated() -> None:
    """These must be changed together with the gate, by whoever closes an item."""
    text = GATE.read_text("utf-8")
    assert "**Not production-ready. No figure is financially validated.**" in text
    rules = load_rules(REPO_DIR / "config")
    transcribed = [
        p
        for p in (REPO_DIR / "config" / "validation").rglob("*.yaml")
        if "origin: manual" in p.read_text("utf-8")
    ]
    hypotheses = yaml.safe_load((REPO_DIR / "config" / "hypotheses.yaml").read_text("utf-8"))
    example = json.loads(
        (REPO_DIR / "docs" / "spikes" / "spike-a-authorization.example.json").read_text("utf-8")
    )
    pending = vars(facts)["_PENDING"]
    open_items = {
        "C1": example["permit_real_execution"] is False,
        "R1": not transcribed,
        "R2": not any(f.mapping == "approved" for f in rules.figures),
        "D2": bool(pending),
        "R4": not hypotheses["hypotheses"],
    }
    listed = {**section("configuration"), **section("review"), **section("source data")}
    assert {key: key in listed for key in open_items} == open_items


@pytest.mark.parametrize("document", COMMAND_DOCS)
def test_every_documented_command_is_one_the_program_accepts(document: str) -> None:
    parser = build_parser()
    commands = 0
    for block in re.findall(r"```bash\n(.*?)```", (REPO_DIR / document).read_text("utf-8"), re.S):
        for line in block.replace("\\\n", " ").splitlines():
            words = shlex.split(re.sub(r"<[^<>]+>", "X", line))
            if words[:1] != ["wi"]:
                continue
            words = ["2027-01-04" if w == "DATE" else w for w in words]
            commands += 1
            try:
                parser.parse_args(words[1:])
            except SystemExit:
                pytest.fail(f"{document}: {line}")
    assert commands
