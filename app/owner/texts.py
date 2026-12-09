"""Fixed customer / owner messages of the owner side and the jobs (Phase 5).

All wording here is [TODO-CLIENT: approve]. Outside the 24h window the matching Meta template
(app/whatsapp/templates.py) is used instead of the free text.
"""

from __future__ import annotations

from app.domain.enums import EscalationReason, Slot

SLOT_AR = {Slot.MORNING: "صباحاً", Slot.EVENING: "مساءً"}
SLOT_EN = {Slot.MORNING: "morning", Slot.EVENING: "evening"}
WEEKDAYS_AR = ["الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"]

# 15-minute rule (spec §14.7)
STILL_CHECKING = {
    "ar": "لا زلنا نتأكد لكم مع المسؤول، دقايق ونرجع لكم خبر 🙏",
    "en": "We're still checking this with our team, we'll get back to you shortly 🙏",
}
PAYMENT_REMINDER = {
    "ar": "هلا 💜 تذكير بسيط: موعد {package} يوم {date} محجوز لكم مؤقتاً بانتظار الدفع، "
    "وينتهي الحجز المؤقت الساعة {until}. إذا تحتاجون أي مساعدة احنا موجودين 🙏",
    "en": "Hi 💜 A quick reminder: {package} on {date} is held for you until {until} while we "
    "wait for the payment. Let us know if you need any help 🙏",
}
HOLD_EXPIRED = {
    "ar": "هلا 💜 انتهت مدة الحجز المؤقت لـ {package} يوم {date}. إذا حابين نكمل الحجز ردوا "
    "علينا ونتأكد لكم من التوفر 🙏",
    "en": "Hi 💜 The temporary hold for {package} on {date} has ended. If you'd like to go "
    "ahead, reply and we'll check availability again 🙏",
}
NUDGE = {
    "ar": "هلا 💜 بس حبينا نذكركم إن موعد {package} يوم {date} محجوز لكم مؤقتاً، وفي طلب "
    "ثاني على نفس الموعد. إذا حابين نثبته لكم ردوا علينا 🙏",
    "en": "Hi 💜 Just a reminder that {package} on {date} is held for you, and someone else is "
    "asking for the same slot. Reply if you'd like us to secure it for you 🙏",
}
BOOKING_CONFIRMED = {
    "ar": "تم تأكيد حجز {package} يوم {date} ✨ شكراً لاختياركم ليلي سيرفس 💜",
    "en": "Your booking of {package} on {date} is confirmed ✨ Thank you for choosing "
    "Lily Service 💜",
}
PAYMENT_LINK = {
    "ar": "تفضلوا رابط الدفع 💜\n{url}\nالموعد محجوز لكم مؤقتاً لين الساعة {until}.",
    "en": "Here is the payment link 💜\n{url}\nThe slot is held for you until {until}.",
}
DEEMA_RECEIVED = {
    "ar": "وصلنا الإشعار، شكراً لكم 💜 بنثبت الحجز ونرسل لكم التأكيد إن شاء الله.",
    "en": "We received the notice, thank you 💜 We'll secure the booking and send you the "
    "confirmation.",
}

REASON_AR: dict[str, str] = {
    EscalationReason.UNDER_24H: "حجز خلال أقل من 24 ساعة",
    EscalationReason.PERIOD_FULL: "الفترة ممتلئة",
    EscalationReason.OUTSIDE_WINDOW_TIME: "وقت توصيل خارج الفترة",
    EscalationReason.HOSTESS_REQUEST: "طلب عاملة ضيافة",
    EscalationReason.TAWZIAT_REQUEST: "طلب ستاند توزيعات",
    EscalationReason.ADD_TO_EXISTING_BOOKING: "إضافة على حجز قائم",
    EscalationReason.UNKNOWN_AREA: "منطقة غير معروفة",
    EscalationReason.STAIRS_CHECK: "درج غير واسع",
    EscalationReason.COMPLAINT: "شكوى",
    EscalationReason.DELIVERY_ISSUE: "مشكلة توصيل",
    EscalationReason.GIFT_ORDER: "طلب هدية",
    EscalationReason.OTHER_POLICY: "استفسار يحتاج المسؤول",
    EscalationReason.TECHNICAL: "مشكلة تقنية",
    EscalationReason.BOOKING_READY_FOR_PAYMENT: "حجز جاهز للدفع",
    EscalationReason.PAYMENT_PROOF_RECEIVED: "وصل إشعار دفع",
}


def lang(language: str | None) -> str:
    return "en" if language == "en" else "ar"
