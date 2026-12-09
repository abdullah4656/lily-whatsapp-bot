from datetime import datetime

import pytest

from app.domain.time import KUWAIT_TZ

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=KUWAIT_TZ)


class Clock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()
