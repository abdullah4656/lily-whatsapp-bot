"""Temporary owner rules: urgent, time-limited changes that never touch the core rules.

Two layers:
- switches (enforced in code, the model cannot get around them):
    pause_bot      no AI replies at all; every chat waits for the owner (fixed system messages,
                   e.g. the paid-booking confirmation, still go out)
    pause_deema    submit_for_payment refuses Deema; the bot offers the payment link
    pause_package  that package is "unavailable" in check_availability / hold / submit
    close_dates    every package is "unavailable" on those dates (from..to, inclusive)
- notes: free text added to every turn as <temporary_owner_rules>, BELOW the hard rules: they adjust
  behaviour but cannot override hard rules (system prompt: conflict → follow the hard rule and
  escalate other_policy).
A rule is active from creation until ends_at (optional) or until it is cancelled.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class RuleKind(StrEnum):
    PAUSE_BOT = "pause_bot"
    PAUSE_DEEMA = "pause_deema"
    PAUSE_PACKAGE = "pause_package"
    CLOSE_DATES = "close_dates"
    NOTE = "note"


@dataclass(frozen=True)
class Rule:
    id: UUID
    kind: str
    value: dict[str, Any]
    created_by: str
    created_at: datetime
    ends_at: datetime | None = None
    cancelled_at: datetime | None = None
    cancelled_by: str | None = None

    def active(self, now: datetime) -> bool:
        return self.cancelled_at is None and (self.ends_at is None or self.ends_at > now)

    def describe(self) -> str:
        """Short human label (Inbox, WhatsApp #rules)."""
        v = self.value
        if self.kind == RuleKind.PAUSE_BOT:
            return "Bot paused (all chats wait for the owner)"
        if self.kind == RuleKind.PAUSE_DEEMA:
            return "Deema paused (payment link only)"
        if self.kind == RuleKind.PAUSE_PACKAGE:
            return f"Package paused: {v.get('package')}"
        if self.kind == RuleKind.CLOSE_DATES:
            same = v.get("from") == v.get("to")
            return f"Closed: {v.get('from')}" + ("" if same else f" → {v.get('to')}")
        return f"Note: {v.get('text', '')}"


@dataclass(frozen=True)
class ActiveRules:
    """What is in force right now (computed per turn from the active rules)."""

    bot_paused: bool = False
    deema_paused: bool = False
    paused_packages: frozenset[str] = frozenset()
    closed: tuple[tuple[date, date], ...] = ()
    notes: tuple[tuple[str, datetime | None], ...] = ()
    rules: tuple[Rule, ...] = field(default=(), compare=False)

    @classmethod
    def from_rules(cls, rules: list[Rule], now: datetime) -> ActiveRules:
        live = [r for r in rules if r.active(now)]
        closed = []
        for r in live:
            if r.kind == RuleKind.CLOSE_DATES:
                try:
                    closed.append(
                        (date.fromisoformat(r.value["from"]), date.fromisoformat(r.value["to"]))
                    )
                except (KeyError, TypeError, ValueError):
                    continue
        return cls(
            bot_paused=any(r.kind == RuleKind.PAUSE_BOT for r in live),
            deema_paused=any(r.kind == RuleKind.PAUSE_DEEMA for r in live),
            paused_packages=frozenset(
                r.value.get("package") for r in live if r.kind == RuleKind.PAUSE_PACKAGE
            ),
            closed=tuple(sorted(closed)),
            notes=tuple(
                (r.value.get("text", ""), r.ends_at) for r in live if r.kind == RuleKind.NOTE
            ),
            rules=tuple(live),
        )

    def date_closed(self, day: date) -> bool:
        return any(start <= day <= end for start, end in self.closed)

    def blocks(self, package: str | None, day: date | None) -> str | None:
        """Why a package/date cannot be offered right now, or None."""
        if package and package in self.paused_packages:
            return "package_paused"
        if day and self.date_closed(day):
            return "date_closed"
        return None

    @property
    def empty(self) -> bool:
        return not (self.bot_paused or self.deema_paused or self.paused_packages or self.closed
                    or self.notes)  # fmt: skip

    def context(self, package_names: dict[str, str], tz) -> str | None:
        """The <temporary_owner_rules> block for the turn context. Closed dates are NOT described:
        check_availability reports them "unavailable" like any blocked day, so the model always
        checks instead of guessing about nearby dates."""
        if not (self.deema_paused or self.paused_packages or self.notes):
            return None
        lines = [
            "<temporary_owner_rules>",
            "Temporary instructions from the owner, active right now. Follow them strictly. They "
            "never override hard_rules: if one would break a hard rule, follow the hard rule and "
            "escalate other_policy. Never mention that these are temporary rules or why.",
        ]
        if self.deema_paused:
            lines.append(
                "- Deema is temporarily unavailable. At the payment step ask only about the payment "
                "link (do not offer Deema). If the customer asks for Deema, say kindly that it is not "
                "available at the moment and offer the payment link."
            )
        if self.paused_packages:
            names = ", ".join(package_names.get(k, k) for k in sorted(self.paused_packages))
            lines.append(
                f"- Temporarily unavailable packages: {names}. Do not offer or book them; if asked, "
                "say they are not available at the moment and suggest another package (check its "
                "availability with check_availability before calling it free)."
            )
        for note, ends in self.notes:
            until = f" (until {ends.astimezone(tz):%Y-%m-%d %H:%M})" if ends else ""
            lines.append(f"- Owner instruction{until}: {note}")
        lines.append("</temporary_owner_rules>")
        return "\n".join(lines)


class RuleError(ValueError):
    pass


def validate(kind: str, value: dict[str, Any] | None, packages: set[str]) -> dict[str, Any]:
    """Normalised value for a new rule, or RuleError."""
    try:
        kind = RuleKind(kind)
    except ValueError:
        raise RuleError(f"unknown rule kind {kind!r}") from None
    value = dict(value or {})
    if kind in (RuleKind.PAUSE_BOT, RuleKind.PAUSE_DEEMA):
        return {}
    if kind == RuleKind.PAUSE_PACKAGE:
        if value.get("package") not in packages:
            raise RuleError("package must be one of " + ", ".join(sorted(packages)))
        return {"package": value["package"]}
    if kind == RuleKind.CLOSE_DATES:
        try:
            start = date.fromisoformat(str(value.get("from")))
            end = date.fromisoformat(str(value.get("to") or value.get("from")))
        except ValueError:
            raise RuleError("dates must be YYYY-MM-DD") from None
        if end < start:
            raise RuleError("'to' is before 'from'")
        if (end - start).days > 90:
            raise RuleError("at most 90 days at once")
        return {"from": start.isoformat(), "to": end.isoformat()}
    note = " ".join(str(value.get("text") or "").split())
    if not note:
        raise RuleError("the instruction text is empty")
    if len(note) > 500:
        raise RuleError("at most 500 characters")
    return {"text": note}


# ---------------------------------------------------------------------------------- stores
class RuleStore(ABC):
    @abstractmethod
    async def add(
        self, kind: str, value: dict, created_by: str, ends_at: datetime | None
    ) -> Rule: ...

    @abstractmethod
    async def cancel(self, rule_id: UUID, by: str, now: datetime) -> Rule | None:
        """Cancels an active rule; None when unknown or already ended."""

    @abstractmethod
    async def recent(self, limit: int = 50) -> list[Rule]:
        """Newest first, active and ended."""

    @abstractmethod
    async def active(self, now: datetime) -> list[Rule]: ...


class InMemoryRuleStore(RuleStore):
    def __init__(self) -> None:
        self.rows: dict[UUID, Rule] = {}

    async def add(self, kind, value, created_by, ends_at) -> Rule:
        rule = Rule(uuid4(), kind, value, created_by, datetime.now(UTC), ends_at)
        self.rows[rule.id] = rule
        return rule

    async def cancel(self, rule_id, by, now) -> Rule | None:
        rule = self.rows.get(rule_id)
        if rule is None or not rule.active(now):
            return None
        self.rows[rule_id] = replace(rule, cancelled_at=now, cancelled_by=by)
        return self.rows[rule_id]

    async def recent(self, limit=50) -> list[Rule]:
        return sorted(self.rows.values(), key=lambda r: r.created_at, reverse=True)[:limit]

    async def active(self, now) -> list[Rule]:
        return sorted((r for r in self.rows.values() if r.active(now)), key=lambda r: r.created_at)


_COLS = "id, kind, value, created_by, created_at, ends_at, cancelled_at, cancelled_by"


def _row(r) -> Rule:
    value = r.value if isinstance(r.value, dict) else json.loads(r.value or "{}")
    return Rule(r.id, r.kind, value, r.created_by, r.created_at, r.ends_at, r.cancelled_at,
                r.cancelled_by)  # fmt: skip


class PostgresRuleStore(RuleStore):
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def add(self, kind, value, created_by, ends_at) -> Rule:
        async with self.sessions() as s, s.begin():
            row = (await s.execute(text(
                f"insert into bot.owner_rules (kind, value, created_by, ends_at) "
                f"values (:k, cast(:v as jsonb), :by, :ends) returning {_COLS}"),
                {"k": kind, "v": json.dumps(value, ensure_ascii=False), "by": created_by,
                 "ends": ends_at})).one()  # fmt: skip
        return _row(row)

    async def cancel(self, rule_id, by, now) -> Rule | None:
        async with self.sessions() as s, s.begin():
            row = (await s.execute(text(
                f"update bot.owner_rules set cancelled_at = :now, cancelled_by = :by "
                f"where id = :id and cancelled_at is null and (ends_at is null or ends_at > :now) "
                f"returning {_COLS}"), {"id": rule_id, "by": by, "now": now})).first()  # fmt: skip
        return _row(row) if row else None

    async def recent(self, limit=50) -> list[Rule]:
        async with self.sessions() as s:
            rows = (await s.execute(text(
                f"select {_COLS} from bot.owner_rules order by created_at desc limit :n"),
                {"n": limit})).all()  # fmt: skip
        return [_row(r) for r in rows]

    async def active(self, now) -> list[Rule]:
        async with self.sessions() as s:
            rows = (await s.execute(text(
                f"select {_COLS} from bot.owner_rules where cancelled_at is null "
                f"and (ends_at is null or ends_at > :now) order by created_at"), {"now": now})).all()  # fmt: skip
        return [_row(r) for r in rows]
