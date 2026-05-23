from uuid import UUID

from sqlalchemy import CheckConstraint, Enum, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from src.enums.consent import ConsentSourceEnum, ConsentTypeEnum
from src.models._base import AbstractBase


class Consent(AbstractBase):
    __tablename__ = "consents"
    # A consent must document a subject — an account (user_id) or an anonymous form lead (subject_email).
    __table_args__ = (CheckConstraint("user_id IS NOT NULL OR subject_email IS NOT NULL", name="consent_has_subject"),)

    consent_type: Mapped[ConsentTypeEnum] = mapped_column(
        Enum(ConsentTypeEnum, native_enum=False, length=64),
        nullable=False,
        index=True,
    )
    granted: Mapped[bool] = mapped_column(nullable=False)
    source: Mapped[ConsentSourceEnum] = mapped_column(
        Enum(ConsentSourceEnum, native_enum=False, length=64),
        nullable=False,
    )
    policy_version: Mapped[str] = mapped_column(String(32), nullable=False)

    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    subject_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
