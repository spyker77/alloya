from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from src.infrastructure.db import get_db
from src.models.user import User
from src.security.auth import (
    ActiveWorkspace,
    get_current_identity_user,
    get_current_jwt_user,
    get_current_user,
    get_onboarding_user,
    require_internal,
    require_jwt_workspace_member,
    require_verified_admin,
    require_verified_jwt_member,
    require_verified_member,
    require_verified_owner,
    require_workspace_admin,
    require_workspace_member,
    require_workspace_owner,
    require_workspace_viewer,
)
from src.services.analytics import AnalyticsService, get_analytics_service
from src.services.api_key import APIKeyService, get_api_key_service
from src.services.assistant import AssistantService, get_assistant_service
from src.services.call import CallService, get_call_service
from src.services.call_session import CallSessionService, get_call_session_service
from src.services.campaign import CampaignService, get_campaign_service
from src.services.compliance import ComplianceService, get_compliance_service
from src.services.consent import ConsentService, get_consent_service
from src.services.health import HealthService, get_health_service
from src.services.integration import IntegrationService, get_integration_service
from src.services.invoice import InvoiceService, get_invoice_service
from src.services.knowledge import KnowledgeService, get_knowledge_service
from src.services.mcp import McpService, get_mcp_service
from src.services.notification import NotificationService, get_notification_service
from src.services.partner import PartnerService, get_partner_service
from src.services.payment import PaymentService, get_payment_service
from src.services.phone_number import PhoneNumberService, get_phone_number_service
from src.services.team import TeamService, get_team_service
from src.services.user import UserService, get_user_service
from src.services.webhook import WebhookService, get_webhook_service
from src.services.workspace import WorkspaceService, get_workspace_service

Db = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
JwtUser = Annotated[User, Depends(get_current_jwt_user)]
IdentityUser = Annotated[User, Depends(get_current_identity_user)]
OnboardingUser = Annotated[User, Depends(get_onboarding_user)]
WorkspaceViewer = Annotated[ActiveWorkspace, Depends(require_workspace_viewer)]
WorkspaceMember = Annotated[ActiveWorkspace, Depends(require_workspace_member)]
WorkspaceAdmin = Annotated[ActiveWorkspace, Depends(require_workspace_admin)]
WorkspaceOwner = Annotated[ActiveWorkspace, Depends(require_workspace_owner)]
VerifiedMember = Annotated[ActiveWorkspace, Depends(require_verified_member)]
VerifiedAdmin = Annotated[ActiveWorkspace, Depends(require_verified_admin)]
VerifiedOwner = Annotated[ActiveWorkspace, Depends(require_verified_owner)]
JwtWorkspaceMember = Annotated[ActiveWorkspace, Depends(require_jwt_workspace_member)]
VerifiedJwtMember = Annotated[ActiveWorkspace, Depends(require_verified_jwt_member)]
InternalOnly = Annotated[None, Depends(require_internal)]
AnalyticsSvc = Annotated[AnalyticsService, Depends(get_analytics_service)]
ApiKeySvc = Annotated[APIKeyService, Depends(get_api_key_service)]
AssistantSvc = Annotated[AssistantService, Depends(get_assistant_service)]
CallSvc = Annotated[CallService, Depends(get_call_service)]
CallSessionSvc = Annotated[CallSessionService, Depends(get_call_session_service)]
CampaignSvc = Annotated[CampaignService, Depends(get_campaign_service)]
ComplianceSvc = Annotated[ComplianceService, Depends(get_compliance_service)]
ConsentSvc = Annotated[ConsentService, Depends(get_consent_service)]
HealthSvc = Annotated[HealthService, Depends(get_health_service)]
IntegrationSvc = Annotated[IntegrationService, Depends(get_integration_service)]
InvoiceSvc = Annotated[InvoiceService, Depends(get_invoice_service)]
KnowledgeSvc = Annotated[KnowledgeService, Depends(get_knowledge_service)]
McpSvc = Annotated[McpService, Depends(get_mcp_service)]
NotificationSvc = Annotated[NotificationService, Depends(get_notification_service)]
PartnerSvc = Annotated[PartnerService, Depends(get_partner_service)]
PaymentSvc = Annotated[PaymentService, Depends(get_payment_service)]
PhoneNumberSvc = Annotated[PhoneNumberService, Depends(get_phone_number_service)]
WebhookSvc = Annotated[WebhookService, Depends(get_webhook_service)]
TeamSvc = Annotated[TeamService, Depends(get_team_service)]
UserSvc = Annotated[UserService, Depends(get_user_service)]
WorkspaceSvc = Annotated[WorkspaceService, Depends(get_workspace_service)]
