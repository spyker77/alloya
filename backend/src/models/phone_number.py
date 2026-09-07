from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Enum, ForeignKey, Integer, LargeBinary, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum, SipTransportEnum, TelephonyProviderEnum
from src.models._base import AbstractBase


class PhoneNumber(AbstractBase):
    __tablename__ = "phone_numbers"

    phone_number: Mapped[str] = mapped_column(String(20), nullable=False, unique=True, index=True)
    friendly_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    country_code: Mapped[str | None] = mapped_column(String(5), nullable=True)
    marketed_number: Mapped[str | None] = mapped_column(String(20), nullable=True)
    provider: Mapped[TelephonyProviderEnum] = mapped_column(
        Enum(TelephonyProviderEnum, native_enum=False, length=64),
        nullable=False,
        default=TelephonyProviderEnum.LIVEKIT,
    )

    source: Mapped[PhoneNumberSourceEnum] = mapped_column(
        Enum(PhoneNumberSourceEnum, native_enum=False, length=64),
        nullable=False,
        index=True,
    )
    status: Mapped[PhoneNumberStatusEnum] = mapped_column(
        Enum(PhoneNumberStatusEnum, native_enum=False, length=64),
        nullable=False,
        index=True,
    )

    capabilities: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    sip_uri: Mapped[str | None] = mapped_column(String(255), nullable=True)
    sip_username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    sip_password_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    sip_password_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sip_transport: Mapped[SipTransportEnum | None] = mapped_column(
        Enum(SipTransportEnum, native_enum=False, length=64),
        nullable=True,
    )
    sip_outbound_proxy: Mapped[str | None] = mapped_column(String(255), nullable=True)
    sip_provider_resource_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    sip_inbound_trunk_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    sip_dispatch_rule_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    last_test_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_test_result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    pooled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    monthly_fee_minor: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rental_reservation_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    rental_anchor_day: Mapped[int | None] = mapped_column(Integer, nullable=True)
    next_charged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_charged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    suspended_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    workspace_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    assistant_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("assistants.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    workspace: Mapped["Workspace | None"] = relationship("Workspace", back_populates="phone_numbers", lazy="raise")
    assistant: Mapped["Assistant | None"] = relationship("Assistant", back_populates="phone_numbers", lazy="raise")
