from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Enum, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.enums.webhook import WebhookDeliveryStatusEnum, WebhookEndpointStatusEnum, WebhookEventTypeEnum
from src.models._base import AbstractBase


class WebhookEndpoint(AbstractBase):
    __tablename__ = "webhook_endpoints"
    __table_args__ = (UniqueConstraint("workspace_id", "url", name="uq_webhook_endpoints_workspace_url"),)

    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    encrypted_secret: Mapped[bytes] = mapped_column(nullable=False)
    encryption_key_version: Mapped[int] = mapped_column(Integer, nullable=False)
    encrypted_previous_secret: Mapped[bytes | None] = mapped_column(nullable=True)
    previous_secret_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[WebhookEndpointStatusEnum] = mapped_column(
        Enum(WebhookEndpointStatusEnum, native_enum=False, length=32),
        nullable=False,
        default=WebhookEndpointStatusEnum.ACTIVE,
        index=True,
    )
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0", default=0)
    event_types: Mapped[list | None] = mapped_column(JSONB(none_as_null=True), nullable=True)

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


class WebhookEvent(AbstractBase):
    __tablename__ = "webhook_events"
    __table_args__ = (
        Index(
            "ix_webhook_events_call_type_unique",
            "call_id",
            "event_type",
            unique=True,
            postgresql_where="call_id IS NOT NULL",
        ),
        Index(
            "ix_webhook_events_campaign_type_occurred_unique",
            "campaign_id",
            "event_type",
            "occurred_at",
            unique=True,
            postgresql_where="campaign_id IS NOT NULL",
        ),
        Index(
            "ix_webhook_events_phone_number_type_occurred_unique",
            "phone_number_id",
            "event_type",
            "occurred_at",
            unique=True,
            postgresql_where="phone_number_id IS NOT NULL",
        ),
        Index(
            "ix_webhook_events_integration_type_occurred_unique",
            "integration_connection_id",
            "event_type",
            "occurred_at",
            unique=True,
            postgresql_where="integration_connection_id IS NOT NULL",
        ),
        Index(
            "ix_webhook_events_subscription_type_occurred_unique",
            "subscription_id",
            "event_type",
            "occurred_at",
            unique=True,
            postgresql_where="subscription_id IS NOT NULL",
        ),
    )

    event_type: Mapped[WebhookEventTypeEnum] = mapped_column(
        Enum(WebhookEventTypeEnum, native_enum=False, length=64),
        nullable=False,
    )
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    call_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("calls.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    campaign_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("campaigns.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    subscription_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("subscriptions.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    phone_number_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("phone_numbers.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    integration_connection_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("integration_connections.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )


class WebhookDelivery(AbstractBase):
    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        UniqueConstraint("event_id", "endpoint_id", name="uq_webhook_deliveries_event_endpoint"),
        Index("ix_webhook_deliveries_due", "status", "next_attempt_at"),
    )

    status: Mapped[WebhookDeliveryStatusEnum] = mapped_column(
        Enum(WebhookDeliveryStatusEnum, native_enum=False, length=32),
        nullable=False,
        default=WebhookDeliveryStatusEnum.PENDING,
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0", default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    event_id: Mapped[UUID] = mapped_column(
        ForeignKey("webhook_events.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    endpoint_id: Mapped[UUID] = mapped_column(
        ForeignKey("webhook_endpoints.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
