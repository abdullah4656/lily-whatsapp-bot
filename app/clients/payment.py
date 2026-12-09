"""PaymentClient → FastAPI POST /api/payment/start (real implementation in Phase 7)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class PaymentStart:
    success: bool
    payment_url: str | None


class PaymentClient(ABC):
    @abstractmethod
    async def start_payment(
        self, cart: dict[str, Any], customer: dict[str, Any], total_amount: Decimal
    ) -> PaymentStart: ...


class FakePaymentClient(PaymentClient):
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def start_payment(self, cart, customer, total_amount) -> PaymentStart:
        self.calls.append({"cart": cart, "customer": customer, "total_amount": total_amount})
        return PaymentStart(True, f"https://pay.example.test/knet/{len(self.calls)}")


class RealPaymentClient(PaymentClient):
    async def start_payment(self, cart, customer, total_amount) -> PaymentStart:
        raise NotImplementedError("Phase 7: needs the FastAPI repo review + PAYMENT_API_KEY")
