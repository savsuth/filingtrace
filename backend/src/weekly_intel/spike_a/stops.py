"""Run states, and the conditions that stop a run (docs/spikes/spike-a-execution.md 4)."""

from __future__ import annotations

from typing import Literal

RunState = Literal["planned", "running", "stopped", "completed", "failed", "interrupted"]

TRANSITIONS: dict[RunState | None, frozenset[RunState]] = {
    None: frozenset({"planned"}),
    "planned": frozenset({"running"}),
    "running": frozenset({"stopped", "completed", "failed", "interrupted"}),
    "stopped": frozenset({"running"}),
    "failed": frozenset({"running"}),
    "interrupted": frozenset({"running"}),
    "completed": frozenset(),
}

StopReason = Literal[
    "http_403",
    "request_budget",
    "projected_budget",  # the sampled filings say that the plan cannot fit (``probe``)
    "file_too_large",
    "disk_space",
    "out_of_scope",
    "gateway_refused",
    "rate_limited",
    "repeated_failures",
    "store_corrupt",
    "plan_diverged",
    "authorization_invalid",
]

# Stops a later session may continue from, once the cause is gone. The others need a
# person first: SEC refused us (403), a limit was reached, or the evidence is inconsistent.
RESUMABLE_STOPS: frozenset[StopReason] = frozenset(
    {"disk_space", "gateway_refused", "rate_limited", "repeated_failures", "authorization_invalid"}
)


class StopExecution(Exception):  # noqa: N818 - a stop is an outcome, not an error
    """Ends the whole run now. It is no network or OS error, so nothing retries it."""

    def __init__(self, reason: StopReason, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason: StopReason = reason
        self.detail = detail
