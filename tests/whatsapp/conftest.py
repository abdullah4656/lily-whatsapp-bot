import itertools
import json
import time
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "meta"
_seq = itertools.count()


def load(name: str, fresh: bool = True) -> dict:
    """Recorded payload. fresh=True re-stamps timestamps to 'now' (keeping their order and each
    load later than the previous one), as Meta would deliver them live."""
    body = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    if fresh:
        base = int(time.time())
        for entry in body.get("entry", []):
            for change in entry.get("changes", []):
                for item in change["value"].get("messages", []) + change["value"].get(
                    "statuses", []
                ):
                    item["timestamp"] = str(base + next(_seq))
    return body


@pytest.fixture
def payload():
    return load
