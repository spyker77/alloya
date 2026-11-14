from datetime import datetime
from uuid import UUID

from sqlalchemy import Computed, DateTime, Enum, Float, ForeignKey, Index, Integer, String, Text, Uuid
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, backref, mapped_column, relationship

from src.enums.campaign import ScheduleTypeEnum
from src.enums.common import CurrencyEnum
from src.enums.fraud import FraudRiskLevelEnum
from src.enums.telephony import (
    CallDirectionEnum,
    CallOutcomeEnum,
    CallStatusEnum,
    EndCallReasonEnum,
    SentimentEnum,
)
from src.models._base import AbstractBase


class Call(AbstractBase):
    __tablename__ = "calls"
    __table_args__ = (
        Index("uq_calls_call_sid", "call_sid", unique=True, postgresql_where="call_sid IS NOT NULL"),
        Index("ix_calls_workspace_created", "workspace_id", "created_at"),
        Index("ix_calls_workspace_status_created", "workspace_id", "status", "created_at"),
        Index("ix_calls_status_ended", "status", "ended_at"),
        Index("ix_calls_campaign_status", "campaign_id", "status"),
        Index("ix_calls_created_at", "created_at"),
        Index("ix_calls_workspace_updated", "workspace_id", "updated_at", "id"),
        Index(
            "uq_calls_client_reference",
            "workspace_id",
            "client_reference",
            unique=True,
            postgresql_where="client_reference IS NOT NULL",
        ),
    )

    direction: Mapped[CallDirectionEnum] = mapped_column(
        Enum(CallDirectionEnum, native_enum=False, length=64),
        nullable=False,
        default=CallDirectionEnum.OUTGOING,
    )
    called_number: Mapped[str] = mapped_column(String(20), nullable=False)
    outgoing_number: Mapped[str] = mapped_column(String(20), nullable=False)
    recording_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    recording_peaks: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    recording_duration: Mapped[float | None] = mapped_column(Float, nullable=True)
    duration: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    billing_plan_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    billing_cycle_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    billing_included_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_call_reason: Mapped[EndCallReasonEnum | None] = mapped_column(
        Enum(EndCallReasonEnum, native_enum=False, length=64),
        nullable=True,
    )
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    sentiment: Mapped[SentimentEnum | None] = mapped_column(
        Enum(SentimentEnum, native_enum=False, length=64),
        nullable=True,
    )
    sentiment_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    mood_curve: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    outcome: Mapped[CallOutcomeEnum | None] = mapped_column(
        Enum(CallOutcomeEnum, native_enum=False, length=64),
        nullable=True,
    )
    outcome_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    outcome_extracted_data: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    fraud_risk_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    fraud_flags: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    fraud_risk_level: Mapped[FraudRiskLevelEnum | None] = mapped_column(
        Enum(FraudRiskLevelEnum, native_enum=False, length=32),
        nullable=True,
    )
    search_vector: Mapped[str | None] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('russian', "
            "replace(replace(coalesce(summary, '') || ' ' || coalesce(outcome_summary, ''), 'ё', 'е'), 'Ё', 'Е'))",
            persisted=True,
        ),
        deferred=True,
        nullable=True,
    )
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    schedule_type: Mapped[ScheduleTypeEnum] = mapped_column(
        Enum(ScheduleTypeEnum, native_enum=False, length=64),
        nullable=False,
        default=ScheduleTypeEnum.IMMEDIATE,
    )
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    call_variables: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    assistant_config: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    assistant_config_history: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    billed_cost: Mapped[int | None] = mapped_column(Integer, default=0)
    currency: Mapped[CurrencyEnum] = mapped_column(
        Enum(CurrencyEnum, native_enum=False, length=64),
        nullable=False,
        default=CurrencyEnum.RUB,
    )
    cost_details: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    turn_tape: Mapped[list | None] = mapped_column(JSONB, nullable=True, deferred=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[CallStatusEnum] = mapped_column(
        Enum(CallStatusEnum, native_enum=False, length=64),
        nullable=False,
        index=True,
        default=CallStatusEnum.QUEUED,
    )
    call_sid: Mapped[str | None] = mapped_column(String(100), nullable=True)
    client_reference: Mapped[str | None] = mapped_column(String(255), nullable=True)
    dial_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    dial_request: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    assistant_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("assistants.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    campaign_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("campaigns.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    phone_number_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("phone_numbers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    team_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("teams.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    parent_call_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("calls.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    workspace: Mapped["Workspace"] = relationship("Workspace", back_populates="calls", lazy="raise")
    assistant: Mapped["Assistant | None"] = relationship("Assistant", back_populates="calls", lazy="raise")
    messages: Mapped[list["Message"]] = relationship(
        "Message",
        back_populates="call",
        cascade="save-update, merge",
        passive_deletes="all",
        order_by="Message.sequence",
        lazy="raise",
    )
    cost_events: Mapped[list["CostEvent"]] = relationship(
        "CostEvent",
        backref=backref("call", lazy="raise"),
        cascade="save-update, merge",
        passive_deletes="all",
        lazy="raise",
    )
    campaign: Mapped["Campaign | None"] = relationship("Campaign", back_populates="calls", lazy="raise")
    phone_number: Mapped["PhoneNumber | None"] = relationship(
        "PhoneNumber",
        backref=backref("calls", lazy="raise"),
        lazy="raise",
    )
    parent_call: Mapped["Call | None"] = relationship(
        "Call",
        remote_side="Call.id",
        foreign_keys=[parent_call_id],
        backref=backref("retry_calls", lazy="raise"),
        lazy="raise",
    )
