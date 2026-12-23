"""A test clock that moves only when the test moves it, for deterministic concurrency tests.

A thread that sleeps on it registers its wake-up time and blocks. The test waits until it
sees exactly the sleepers it expects, then advances the clock to wake them. No real time
passes, so the order of events is fixed by the test, not by the scheduler.

Plain Python (no pytest), so the edgartools subprocess tests can import it too.
"""

from __future__ import annotations

import threading

TIMEOUT = 10.0  # real seconds before a stuck test fails instead of hanging


class ManualClock:
    def __init__(self, now: float = 100.0) -> None:
        self._now = now
        self._wakeups: list[float] = []
        self._cond = threading.Condition()

    def __call__(self) -> float:
        with self._cond:
            return self._now

    def sleep(self, seconds: float) -> None:
        with self._cond:
            wake = self._now + seconds
            self._wakeups.append(wake)
            self._cond.notify_all()
            try:
                if not self._cond.wait_for(lambda: self._now >= wake, TIMEOUT):
                    raise TimeoutError(f"the test clock never reached {wake}")
            finally:
                self._wakeups.remove(wake)
                self._cond.notify_all()

    def advance_to(self, moment: float) -> None:
        with self._cond:
            self._now = moment
            self._cond.notify_all()

    def wait_for_sleepers(self, *wakeups: float) -> None:
        """Block until exactly these wake-up times are pending (to the microsecond)."""
        expected = sorted(round(w, 6) for w in wakeups)

        def pending() -> list[float]:
            return sorted(round(w, 6) for w in self._wakeups)

        with self._cond:
            if not self._cond.wait_for(lambda: pending() == expected, TIMEOUT):
                raise TimeoutError(f"pending wake-ups {pending()}, expected {expected}")
