"""Builds the set of clients for the app: fakes when USE_FAKE_CLIENTS=true, real otherwise."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.clients.payment import FakePaymentClient, PaymentClient, RealPaymentClient
from app.clients.shopify import FakeShopifyClient, RealShopifyClient, ShopifyClient
from app.clients.transcriber import FakeTranscriber, RealTranscriber, Transcriber
from app.clients.whatsapp import FakeWhatsAppClient, RealWhatsAppClient, WhatsAppClient
from app.config import Settings
from app.repositories.booking import BookingRepository
from app.repositories.fake_booking import FakeBookingRepository
from app.repositories.postgres_booking import PostgresBookingRepository
from app.seed.data import fake_shopify_prices


def _real_shopify(settings: Settings) -> ShopifyClient:
    if not (settings.shopify_store_domain and settings.shopify_admin_api_token):
        raise RuntimeError(
            "SHOPIFY_STORE_DOMAIN and SHOPIFY_ADMIN_API_TOKEN are required with real clients"
        )
    return RealShopifyClient(
        settings.shopify_store_domain,
        settings.shopify_admin_api_token.get_secret_value(),
        settings.shopify_api_version,
        settings.http_timeout_seconds,
    )


def _secret(value) -> str | None:
    return value.get_secret_value() if value else None


def _real_whatsapp(settings: Settings) -> WhatsAppClient:
    token = _secret(settings.whatsapp_token)
    if not (token and settings.whatsapp_phone_number_id):
        raise RuntimeError(
            "WHATSAPP_TOKEN and WHATSAPP_PHONE_NUMBER_ID are required with real clients"
        )
    return RealWhatsAppClient(
        token,
        settings.whatsapp_phone_number_id,
        settings.whatsapp_api_version,
        settings.http_timeout_seconds,
    )


def _real_transcriber(settings: Settings) -> Transcriber:
    key = _secret(settings.transcription_api_key)
    if not key:
        raise RuntimeError("TRANSCRIPTION_API_KEY is required with real clients")
    return RealTranscriber(key, settings.transcription_api_url, settings.transcription_model)


@dataclass
class Clients:
    booking: BookingRepository
    shopify: ShopifyClient
    payment: PaymentClient
    whatsapp: WhatsAppClient
    transcriber: Transcriber


def build_clients(
    settings: Settings, session_factory: async_sessionmaker[AsyncSession] | None
) -> Clients:
    if settings.use_fake_clients:
        return Clients(
            booking=FakeBookingRepository(),
            shopify=FakeShopifyClient(fake_shopify_prices()),
            payment=FakePaymentClient(),
            whatsapp=FakeWhatsAppClient(),
            transcriber=FakeTranscriber(),
        )
    if session_factory is None:
        raise RuntimeError("Real clients need a database session factory")
    if settings.fake_external_clients:
        if settings.app_env == "prod":
            raise RuntimeError("FAKE_EXTERNAL_CLIENTS is for staging only, never with APP_ENV=prod")
        # With WhatsApp credentials (e.g. Meta's free test number) staging talks to real WhatsApp,
        # and with a transcription key it understands voice notes; Shopify and payment stay faked.
        real_wa = bool(settings.whatsapp_token and settings.whatsapp_phone_number_id)
        real_voice = bool(_secret(settings.transcription_api_key))
        return Clients(
            booking=PostgresBookingRepository(session_factory),
            shopify=FakeShopifyClient(fake_shopify_prices()),
            payment=FakePaymentClient(),
            whatsapp=_real_whatsapp(settings) if real_wa else FakeWhatsAppClient(),
            transcriber=_real_transcriber(settings) if real_voice else FakeTranscriber(fail=True),
        )
    return Clients(
        booking=PostgresBookingRepository(session_factory),
        shopify=_real_shopify(settings),
        payment=RealPaymentClient(),
        whatsapp=_real_whatsapp(settings),
        transcriber=_real_transcriber(settings),
    )
