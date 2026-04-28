from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Integer, LargeBinary, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.enums.telephony import (
    PhoneNumberSourceEnum,
    PhoneNumberStatusEnum,
    SipTransportEnum,
    TelephonyProviderEnum,
)
from src.models._base import AbstractBase


class PhoneNumber(AbstractBase):
    __tablename__ = "phone_numbers"

    phone_number: Mapped[str] = mapped_column(String(20), nullable=False, unique=True, index=True)
    friendly_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    country_code: Mapped[str | None] = mapped_column(String(5), nullable=True)
    # BYOC FORWARDING only: the customer's carrier-issued number that callers
    # actually dial. ``phone_number`` is the receiver we rent on Voximplant
    # — the customer never advertises that one.
    marketed_number: Mapped[str | None] = mapped_column(String(20), nullable=True)
    provider: Mapped[TelephonyProviderEnum] = mapped_column(
        Enum(TelephonyProviderEnum, native_enum=False),
        nullable=False,
        default=TelephonyProviderEnum.TWILIO,
    )

    source: Mapped[PhoneNumberSourceEnum] = mapped_column(
        Enum(PhoneNumberSourceEnum, native_enum=False),
        nullable=False,
        index=True,
    )
    status: Mapped[PhoneNumberStatusEnum] = mapped_column(
        Enum(PhoneNumberStatusEnum, native_enum=False),
        nullable=False,
        index=True,
    )

    capabilities: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # BYOC SIP fields — populated only when source=byoc_sip.
    sip_uri: Mapped[str | None] = mapped_column(String(255), nullable=True)
    sip_username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    sip_password_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    sip_password_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sip_transport: Mapped[SipTransportEnum | None] = mapped_column(
        Enum(SipTransportEnum, native_enum=False),
        nullable=True,
    )
    sip_register_required: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    sip_outbound_proxy: Mapped[str | None] = mapped_column(String(255), nullable=True)
    sip_provider_resource_id: Mapped[str | None] = mapped_column(String(100), nullable=True)

    last_test_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_test_result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    monthly_fee_minor: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")

    # Rental billing anchors. NULL on BYOC rows — only ``provider_rented`` is
    # debited from ``Subscription.credit_balance`` on a monthly cycle.
    next_charged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_charged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    suspended_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    assistant_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("assistants.id", ondelete="SET NULL"),
        nullable=True,
    )
    workspace: Mapped["Workspace"] = relationship("Workspace", back_populates="phone_numbers", lazy="raise")
    assistant: Mapped["Assistant | None"] = relationship("Assistant", back_populates="phone_numbers", lazy="raise")
