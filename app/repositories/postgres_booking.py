"""BookingRepository backed by Supabase Postgres (user lily_bot).

Every booking rule lives in SQL (public.slot_status and the hold functions in
sql/supabase/supabase-migration-2026-12-whatsapp-holds.sql). This class only calls them.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.enums import HoldStatus, HoldType, Slot, SlotStatus
from app.repositories.booking import (
    BookingRepository,
    DeliveryZone,
    HoldInfo,
    HoldRequest,
    HoldResult,
    Product,
)


def _json(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    return value if isinstance(value, dict) else json.loads(value)


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _hold_result(data: dict[str, Any]) -> HoldResult:
    hold_id = data.get("hold_id")
    return HoldResult(
        status=data["status"],
        hold_id=UUID(hold_id) if hold_id else None,
        expires_at=_dt(data.get("expires_at")),
    )


class PostgresBookingRepository(BookingRepository):
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = session_factory

    async def _scalar(self, sql: str, **params: Any) -> Any:
        async with self._sessions() as s, s.begin():
            return await s.scalar(text(sql), params)

    async def get_products(self) -> list[Product]:
        sql = text(
            "select id::text, name, shopify_product_id::text, linked_product_id::text, "
            "is_bookable, is_active from public.products order by name"
        )
        async with self._sessions() as s:
            rows = (await s.execute(sql)).all()
        return [Product(*row) for row in rows]

    async def get_delivery_zones(self) -> list[DeliveryZone]:
        # Live holds each area 8 times (the schema file's INSERT ran repeatedly): identical copies
        # collapse to the oldest row. Copies with different prices stay apart, and the alias
        # sync then refuses to guess between them.
        sql = text(
            "select id::text, governorate, area_name, price from ("
            " select distinct on (governorate, area_name, price)"
            "  id, governorate, area_name, price, sort_order from public.delivery_zones"
            "  where is_active order by governorate, area_name, price, created_at, id"
            ") z order by sort_order, governorate, area_name"
        )
        async with self._sessions() as s:
            rows = (await s.execute(sql)).all()
        return [DeliveryZone(*row) for row in rows]

    async def slot_status(self, product_id: str, day: date, slot: Slot) -> SlotStatus:
        value = await self._scalar(
            "select public.slot_status(:p, :d, :s)", p=product_id, d=day, s=slot.value
        )
        return SlotStatus(value)

    async def create_hold(self, request: HoldRequest) -> HoldResult:
        data = _json(
            await self._scalar(
                "select public.create_booking_hold(:p, :d, :s, :conv, :phone, :type, :mins, :ovr, :key)",
                p=request.product_id,
                d=request.booking_date,
                s=request.slot.value,
                conv=request.conversation_id,
                phone=request.phone,
                type=request.hold_type.value,
                mins=request.minutes,
                ovr=request.capacity_override,
                key=request.idempotency_key,
            )
        )
        return _hold_result(data)

    async def upgrade_hold(self, hold_id: UUID, hold_type: HoldType, minutes: int) -> HoldResult:
        data = _json(
            await self._scalar(
                "select public.upgrade_booking_hold(:h, :t, :m)",
                h=hold_id,
                t=hold_type.value,
                m=minutes,
            )
        )
        return _hold_result(data)

    async def release_hold(self, hold_id: UUID, status: HoldStatus) -> HoldStatus:
        if status not in (HoldStatus.RELEASED, HoldStatus.EXPIRED):
            raise ValueError("release status must be 'released' or 'expired'")
        data = _json(
            await self._scalar(
                "select public.release_booking_hold(:h, :s)", h=hold_id, s=status.value
            )
        )
        if data["status"] == "not_found":
            raise KeyError(hold_id)
        return HoldStatus(data["status"])

    async def get_hold(self, hold_id: UUID) -> HoldInfo | None:
        data = _json(await self._scalar("select public.get_booking_hold(:h)", h=hold_id))
        if data is None:
            return None
        booking = data.get("converted_booking_id")
        return HoldInfo(
            hold_id=UUID(data["hold_id"]),
            status=HoldStatus(data["status"]),
            expires_at=_dt(data["expires_at"]),
            converted_booking_id=UUID(booking) if booking else None,
        )
