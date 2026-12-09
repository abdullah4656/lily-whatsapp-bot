import re
from decimal import Decimal
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import pytest

from app.pricing.delivery import DeliveryMatcher
from app.repositories.booking import DeliveryZone

SCHEMA = (
    Path(__file__).resolve().parents[2] / "docs/reference/lily-service-project/supabase-schema.sql"
)


def real_zones() -> list[DeliveryZone]:
    """The 131 zones from the reference schema seed (falls back to a small sample)."""
    if not SCHEMA.exists():
        return [
            DeliveryZone("z1", "محافظة حولي", "السالمية", Decimal("3")),
            DeliveryZone("z2", "محافظة الأحمدي", "صباح الأحمد 1", Decimal("7")),
            DeliveryZone("z3", "محافظة الأحمدي", "صباح الأحمد 2", Decimal("7")),
        ]
    rows = re.findall(
        r"\('([^']+)',\s*'([^']+)',\s*(\d+\.\d+),\s*\d+\)", SCHEMA.read_text(encoding="utf-8")
    )
    return [DeliveryZone(str(uuid5(NAMESPACE_URL, a)), g, a, Decimal(f)) for g, a, f in rows]


@pytest.fixture(scope="session")
def matcher() -> DeliveryMatcher:
    return DeliveryMatcher(real_zones())
