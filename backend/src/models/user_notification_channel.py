from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Enum, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.enums.notification import NotificationChannelKindEnum, NotificationChannelStatusEnum
from src.models._base import AbstractBase


class UserNotificationChannel(AbstractBase):
    # EMAIL bindings auto-provision to ACTIVE; TELEGRAM/MAX start PENDING with an
    # enrollment_token that /start trades for a chat id, flipping status to ACTIVE.
    # (user_id, kind) unique — re-enrolling replaces the prior chat id rather than paralleling.
    __tablename__ = "user_notification_channels"

    kind: Mapped[NotificationChannelKindEnum] = mapped_column(
        Enum(NotificationChannelKindEnum, native_enum=False),
        nullable=False,
        index=True,
    )
    status: Mapped[NotificationChannelStatusEnum] = mapped_column(
        Enum(NotificationChannelStatusEnum, native_enum=False),
        nullable=False,
        default=NotificationChannelStatusEnum.PENDING,
        index=True,
    )
    destination: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        default="",
        comment="Email address for EMAIL; chat_id for TELEGRAM/MAX. Empty while pending.",
    )
    enrollment_token: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        unique=True,
        index=True,
    )
    enrollment_token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    user: Mapped["User"] = relationship("User", lazy="raise")

    __table_args__ = (UniqueConstraint("user_id", "kind", name="uq_user_notification_channels_user_kind"),)
