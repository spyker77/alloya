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
from src.models.integration import IntegrationConnection
from src.models.knowledge_document import KnowledgeDocument
from src.models.mcp import McpConnection
from src.models.phone_number import PhoneNumber
from src.models.team import Team
from src.models.webhook import WebhookDelivery, WebhookEndpoint, WebhookEvent
from src.models.workspace import WorkspaceInvite
from src.models.workspace_membership import WorkspaceMembership
from src.models.workspace_membership_event import WorkspaceMembershipEvent

# Every model carrying workspace_id. Declared in full on purpose: a completeness test asserts
# this equals the set the ORM actually has, so a new tenant table fails until it is placed.
WORKSPACE_SCOPED = (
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
    IntegrationConnection,
    Invoice,
    KnowledgeDocument,
    LegalEntityProfile,
    McpConnection,
    Payment,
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
    """Confine ORM reads to one workspace for the duration — for surfaces that resolve their
    caller outside the HTTP dependency chain (WebSockets, MCP)."""
    token = bind_workspace(workspace_id)
    try:
        yield
    finally:
        release_workspace(token)


@event.listens_for(Session, "do_orm_execute")
def _scope_to_active_workspace(state) -> None:
    """Confine every ORM read to the request's workspace.

    Only fires when a request bound one — the scheduled sweeps never do, so they keep their
    deliberate cross-workspace reach. A request that genuinely needs to cross workspaces opts
    out with .execution_options(cross_workspace=True).
    """
    if not state.is_select or state.is_column_load or state.is_relationship_load:
        return
    if state.execution_options.get(CROSS_WORKSPACE):
        return
    workspace_id = _active_workspace.get()
    if workspace_id is None:
        return
    for model in WORKSPACE_SCOPED:
        # The criteria is built EAGERLY rather than as a lambda: lambda criteria go through
        # SQLAlchemy's lambda-SQL cache, and tenant isolation must not depend on that.
        state.statement = state.statement.options(
            with_loader_criteria(
                model,
                model.workspace_id == workspace_id,
                include_aliases=True,
            )
        )
