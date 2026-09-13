from uuid import UUID

from sqlalchemy import Boolean, Computed, Enum, ForeignKey, Integer, Text
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.enums.telephony import MessageKindEnum, SpeakerEnum
from src.models._base import AbstractBase


class Message(AbstractBase):
    __tablename__ = "messages"

    speaker: Mapped[SpeakerEnum] = mapped_column(
        Enum(SpeakerEnum, native_enum=False, length=64),
        nullable=False,
    )
    kind: Mapped[MessageKindEnum] = mapped_column(
        Enum(MessageKindEnum, native_enum=False, length=32),
        nullable=False,
        server_default=MessageKindEnum.SPEECH.name,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    interrupted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    audio_offset_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    citations: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    action_outcome: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    search_vector: Mapped[str | None] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('russian', replace(replace(content, 'ё', 'е'), 'Ё', 'Е'))", persisted=True),
        deferred=True,
        nullable=True,
    )

    call_id: Mapped[UUID] = mapped_column(ForeignKey("calls.id", ondelete="CASCADE"), nullable=False, index=True)

    call: Mapped["Call"] = relationship("Call", back_populates="messages", lazy="raise")
