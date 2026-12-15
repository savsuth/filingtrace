from __future__ import annotations

import pytest
from sqlalchemy import Engine

from weekly_intel.db.locks import StageLockedError, lock_key, stage_lock

pytestmark = pytest.mark.db


def test_lock_key_is_stable_and_distinct() -> None:
    assert lock_key("collect") == lock_key("collect")
    assert lock_key("collect") != lock_key("synthesize")


def test_second_holder_is_refused_until_release(engine: Engine) -> None:
    with engine.connect() as first, engine.connect() as second:
        with stage_lock(first, "collect"):
            with pytest.raises(StageLockedError, match="collect"), stage_lock(second, "collect"):
                pass
            with stage_lock(second, "synthesize"):
                pass
        with stage_lock(second, "collect"):
            pass
