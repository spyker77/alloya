from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar, Token
from uuid import UUID

from sqlalchemy import event
from sqlalchemy.orm import Session, with_loader_criteria

from src.models.api_key import APIKey
from src.models.assistant import Assistant
from src.models.assistant_guideline import AssistantGuideline
from src.models.balance_entry import BalanceEntry
from src.models.billing import Invoice, LegalEntityProfile, Payment, Subscription
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.campaign import Campaign
from src.models.campaign_attestation import CampaignAttestation
from src.models.compliance_audit_event import ComplianceAuditEvent
from src.models.conversion_event import ConversionEvent
from src.models.cost_event import CostEvent
from src.models.do_not_call import DoNotCallNumber
from src.models.financial_archive import FinancialArchive
from src.models.integration import IntegrationConnection
from src.models.knowledge_document import KnowledgeDocument
from src.models.mcp import McpConnection
from src.models.pending_external_deletion import PendingExternalDeletion
from src.models.phone_number import PhoneNumber
from src.models.team import Team
from src.models.webhook import WebhookDelivery, WebhookEndpoint, WebhookEvent
from src.models.workspace import WorkspaceInvite
from src.models.workspace_membership import WorkspaceMembership
from src.models.workspace_membership_event import WorkspaceMembershipEvent

WORKSPACE_SCOPED = (
    DoNotCallNumber,
    APIKey,
    Assistant,
    AssistantGuideline,
    BalanceEntry,
    Call,
    CallSession,
    Campaign,
    CampaignAttestation,
    ComplianceAuditEvent,
    ConversionEvent,
    CostEvent,
    FinancialArchive,
    IntegrationConnection,
    Invoice,
    KnowledgeDocument,
    LegalEntityProfile,
    McpConnection,
    Payment,
    PendingExternalDeletion,
    PhoneNumber,
    Subscription,
    Team,
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEvent,
    WorkspaceInvite,
    WorkspaceMembership,
    WorkspaceMembershipEvent,
)

CROSS_WORKSPACE = "cross_workspace"

_active_workspace: ContextVar[UUID | None] = ContextVar("active_workspace", default=None)


def bind_workspace(workspace_id: UUID) -> Token:
    return _active_workspace.set(workspace_id)


def release_workspace(token: Token) -> None:
    _active_workspace.reset(token)


def current_workspace() -> UUID | None:
    return _active_workspace.get()


@asynccontextmanager
async def workspace_scope(workspace_id: UUID) -> AsyncIterator[None]:
    token = bind_workspace(workspace_id)
    try:
        yield
    finally:
        release_workspace(token)


@event.listens_for(Session, "do_orm_execute")
def _scope_to_active_workspace(state) -> None:
    if not state.is_select or state.is_column_load or state.is_relationship_load:
        return
    if state.execution_options.get(CROSS_WORKSPACE):
        return
    workspace_id = _active_workspace.get()
    if workspace_id is None:
        return
    for model in WORKSPACE_SCOPED:
        state.statement = state.statement.options(
            with_loader_criteria(
                model,
                model.workspace_id == workspace_id,
                include_aliases=True,
            )
        )
