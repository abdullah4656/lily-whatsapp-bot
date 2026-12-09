"""Shared business vocabulary. Values match the SQL CHECK constraints and §4.6 / §14.7 of the spec."""

from enum import StrEnum


class Slot(StrEnum):
    MORNING = "morning"
    EVENING = "evening"

    @property
    def other(self) -> "Slot":
        return Slot.EVENING if self is Slot.MORNING else Slot.MORNING


class SlotStatus(StrEnum):
    """Result of public.slot_status(), in the order the checks run."""

    NOT_BOOKABLE = "not_bookable"
    PAST = "past"
    UNDER_24H = "under_24h"
    BLOCKED = "blocked"
    PACKAGE_BOOKED = "package_booked"
    LINKED_BOOKED = "linked_booked"
    PERIOD_FULL = "period_full"
    AVAILABLE = "available"


class HoldType(StrEnum):
    SOFT = "soft"
    PAYMENT = "payment"


class HoldStatus(StrEnum):
    ACTIVE = "active"
    CONVERTED = "converted"
    EXPIRED = "expired"
    RELEASED = "released"


class ConversationMode(StrEnum):
    BOT = "bot"
    WAITING_OWNER = "waiting_owner"
    HUMAN = "human"


class ConversationRole(StrEnum):
    CUSTOMER = "customer"
    GIFT_RECIPIENT = "gift_recipient"


class FloorRule(StrEnum):
    GROUND_ONLY = "ground_only"
    WIDE_STAIRS = "wide_stairs"


class EscalationReason(StrEnum):
    UNDER_24H = "under_24h"
    PERIOD_FULL = "period_full"
    OUTSIDE_WINDOW_TIME = "outside_window_time"
    HOSTESS_REQUEST = "hostess_request"
    TAWZIAT_REQUEST = "tawziat_request"
    ADD_TO_EXISTING_BOOKING = "add_to_existing_booking"
    UNKNOWN_AREA = "unknown_area"
    STAIRS_CHECK = "stairs_check"
    COMPLAINT = "complaint"
    DELIVERY_ISSUE = "delivery_issue"
    GIFT_ORDER = "gift_order"
    OTHER_POLICY = "other_policy"
    TECHNICAL = "technical"
    BOOKING_READY_FOR_PAYMENT = "booking_ready_for_payment"
    PAYMENT_PROOF_RECEIVED = "payment_proof_received"

    @property
    def is_blocking(self) -> bool:
        return self not in NON_BLOCKING_REASONS


NON_BLOCKING_REASONS: frozenset[EscalationReason] = frozenset(
    {EscalationReason.BOOKING_READY_FOR_PAYMENT, EscalationReason.PAYMENT_PROOF_RECEIVED}
)


class AlertStatus(StrEnum):
    OPEN = "open"
    APPROVED = "approved"
    REJECTED = "rejected"
    RESOLVED = "resolved"
