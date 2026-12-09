"""Meta-approved message templates (spec §6, §14.8). Required outside the 24h window and for
first contact with a new number (gift recipients).

Names and parameters are fixed here; the wording below is the DRAFT to submit to Meta and is
[TODO-CLIENT: approve wording]. A template cannot be sent until Meta approves it.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Template:
    name: str
    language: str
    params: tuple[str, ...]
    draft_body: str  # {{1}}, {{2}} … in param order
    category: str = "UTILITY"

    def render_params(self, values: dict[str, str]) -> list[str]:
        missing = [p for p in self.params if not values.get(p)]
        if missing:
            raise ValueError(f"template {self.name}: missing {missing}")
        extra = set(values) - set(self.params)
        if extra:
            raise ValueError(f"template {self.name}: unexpected {sorted(extra)}")
        return [str(values[p]) for p in self.params]


TEMPLATES: dict[str, Template] = {
    t.name: t
    for t in [
        Template(
            "payment_reminder",
            "ar",
            ("customer_name", "package", "date"),
            "هلا {{1}} 💜 تذكير بسيط: حجز {{2}} يوم {{3}} محجوز لكم مؤقتاً بانتظار الدفع. "
            "إذا تحتاجون أي مساعدة احنا موجودين 🙏",
        ),
        Template(
            "hold_expired",
            "ar",
            ("customer_name", "package", "date"),
            "هلا {{1}} 💜 انتهت مدة الحجز المؤقت لـ {{2}} يوم {{3}}. "
            "إذا حابين نكمل الحجز ردوا علينا ونتأكد لكم من التوفر 🙏",
        ),
        Template(
            "gift_recipient_intro",
            "ar",
            ("sender_name", "package"),
            "السلام عليكم، معاكم شركة Lily Service 💜 واصالكم هدية من {{1}}، عبارة عن {{2}} ✨ "
            "بس ما عليكم أمر، يرجى إبلاغنا باليوم والعنوان المناسب لكم.",
        ),
        Template(
            "booking_confirmed",
            "ar",
            ("customer_name", "package", "date", "slot"),
            "هلا {{1}} 💜 تم تأكيد حجز {{2}} يوم {{3}} {{4}} ✨ شكراً لاختياركم ليلي سيرفس.",
        ),
        Template(
            "owner_alert",
            "ar",
            ("summary",),
            "🔔 تنبيه من بوت الواتساب: {{1}}",
        ),
    ]
}


def get_template(name: str) -> Template:
    try:
        return TEMPLATES[name]
    except KeyError:
        raise ValueError(f"unknown template: {name}") from None
