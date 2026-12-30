"""How a report is written: the rules a model is given, and those a program can check.

``docs/editorial-standard.md`` is the standard for people and models who write the notes of a
company's report. Here is the part of it that does not need a reader's judgment. None of it is
about one company or industry. Whether a sentence is true to its source is checked elsewhere
(``company.check_note``), and whether it is any good takes a person.
"""

from __future__ import annotations

import re

STYLE = """\
- Write plain, professional English, as in equity research. Make one point per claim, in \
sentences of at most 35 words, and use the precise word rather than the impressive one.
- Do not only repeat a figure. Say what changed, what shows it, why it matters and what it may \
lead to, as far as the evidence goes.
- Separate what may be temporary from what may last, and say when the evidence cannot tell.
- Connect figures that explain each other: growth with margins, profit with cash, cash with \
working capital, debt with commitments.
- Name the period, the company and the unit. Give a change in a percentage in percentage points.
- Use no contractions, conversational phrases, promotion or drama. A company is neither \
succeeding nor failing; its figures changed.
"""

_LONGEST_SENTENCE = 40  # words; a list of dated amounts needs more than the 35 asked for
_LONGEST_STATEMENT = 95
_MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
_RULES = tuple(
    (re.compile(pattern, re.IGNORECASE), problem)
    for pattern, problem in (
        (
            r"\b\w+n't\b|\b\w+'(?:re|ve|ll)\b|\b(?:it|that|there|here|what|let)'s\b",
            "write the contraction out",
        ),
        (
            r"\b(?:big|huge|lots?(?= of\b)|kind of|sort of|basically|obviously|really|of course|"
            r"gets?|got|going forward|bottom line|keep an eye on|took a hit)\b",
            "too conversational",
        ),
        (
            r"\b(?:impressive\w*|stellar|remarkabl[ey]|incredibl[ey]|explosive\w*|skyrocket\w*|"
            r"soar(?:s|ed|ing)|surg(?:es|ed|ing)|plummet\w*|plung(?:es|ed|ing)|stunning\w*|"
            r"massive\w*|unprecedented|world-class|best-in-class|game-chang\w+|alarming\w*|"
            r"disastrous\w*)\b",
            "promotional or dramatic",
        ),
        (r"\bin (?:thousands|millions|billions) of dollars\b", "put the unit with the amount"),
        (rf"\b\d{{1,2}} (?:{_MONTHS}) \d{{4}}|\b\d{{4}}-\d{{2}}-\d{{2}}\b", "write March 5, 2026"),
        (r"\b(?:first|second|third|fourth) quarter of (?:the )?fiscal\b", "write Q3 FY2026"),
        (r"\bfiscal (?:year )?\d{4}\b", "write FY2026"),
    )
)
# Words that turn what a filing states into a reading of it.
_READING = re.compile(
    r"\b(?:likely|unlikely|probably|arguably|clearly|suggests?|appears? to|seems?)\b", re.IGNORECASE
)
_DISPROOF = re.compile(r"\bwould (?:disprove|contradict|weaken)\b", re.IGNORECASE)


def sentences(value: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z])", value.strip()) if s]


def style_problems(value: str, label: str) -> list[str]:
    """What the standard asks to change in a statement, or nothing."""
    plain = value.replace("\u2019", "'")
    found = [f"{m.group()!r}: {what}" for rule, what in _RULES if (m := rule.search(plain))]
    if not plain.rstrip().endswith("."):
        found.append("end with a full stop")
    if long := [s for s in sentences(plain) if len(s.split()) > _LONGEST_SENTENCE]:
        found.append(f"{long[0][:40]!r}...: a sentence of {len(long[0].split())} words")
    if (words := len(plain.split())) > _LONGEST_STATEMENT:
        found.append(f"{words} words: make one point per statement")
    if label == "fact" and (reading := _READING.search(plain)):
        found.append(f"{reading.group()!r}: a fact is what a filing states, not a reading of it")
    if label == "hypothesis" and not _DISPROOF.search(plain):
        found.append("say what would disprove it")
    return found
