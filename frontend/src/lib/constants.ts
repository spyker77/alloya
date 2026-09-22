import type {
	CallStatusEnum,
	PaymentStatusEnum,
	ScheduleTypeEnum,
	SpeakerEnum,
	SubscriptionStatusEnum
} from '$lib/api/generated';

import {
	AgentRoleEnum as AgentRole,
	AssistantGuidelineStatusEnum as AssistantGuidelineStatus,
	CallDirectionEnum as CallDirection,
	CallPurposeEnum as CallPurpose,
	CallSearchFieldEnum as CallSearchField,
	CallSignatureStatusEnum as CallSignatureStatus,
	CallStatusEnum as CallStatus,
	CampaignStatusEnum as CampaignStatus,
	FirstMessageModeEnum as FirstMessageMode,
	IntegrationAuthFieldKindEnum as IntegrationAuthFieldKind,
	IntegrationAuthTypeEnum as IntegrationAuthType,
	IntegrationStatusEnum as IntegrationStatus,
	KnowledgeDocumentStatusEnum as KnowledgeDocumentStatus,
	LegalEntityProfileStatusEnum as LegalEntityProfileStatus,
	McpAuthTypeEnum as McpAuthType,
	McpTransportEnum as McpTransport,
	NotificationChannelKindEnum as NotificationChannelKind,
	NotificationChannelStatusEnum as NotificationChannelStatus,
	NotificationEnrollmentEnum as NotificationEnrollment,
	PartnerTierEnum as PartnerTier,
	PaymentStatusEnum as PaymentStatus,
	PhoneNumberSourceEnum as PhoneNumberSource,
	PhoneNumberStatusEnum as PhoneNumberStatus,
	PlanChangeDirectionEnum as PlanChangeDirection,
	ScheduleTypeEnum as ScheduleType,
	SentimentEnum as Sentiment,
	SpeakerEnum as Speaker,
	SubscriptionStatusEnum as SubscriptionStatus,
	WorkspaceRoleEnum as WorkspaceRole
} from '$lib/api/generated';

export {
	AgentRole,
	AssistantGuidelineStatus,
	CallDirection,
	CallPurpose,
	CallSearchField,
	CallSignatureStatus,
	CallStatus,
	CampaignStatus,
	FirstMessageMode,
	IntegrationAuthFieldKind,
	IntegrationAuthType,
	IntegrationStatus,
	KnowledgeDocumentStatus,
	LegalEntityProfileStatus,
	McpAuthType,
	McpTransport,
	NotificationChannelKind,
	NotificationChannelStatus,
	NotificationEnrollment,
	PartnerTier,
	PaymentStatus,
	PhoneNumberSource,
	PhoneNumberStatus,
	PlanChangeDirection,
	ScheduleType,
	Sentiment,
	Speaker,
	SubscriptionStatus,
	WorkspaceRole
};

export type CallStatusType = CallStatusEnum;

export const CALL_TERMINAL_STATUS: Readonly<Record<CallStatusType, boolean>> = {
	[CallStatus.SCHEDULED]: false,
	[CallStatus.QUEUED]: false,
	[CallStatus.PROCESSING]: false,
	[CallStatus.COMPLETED]: true,
	[CallStatus.CANCELLED]: true,
	[CallStatus.REJECTED]: true,
	[CallStatus.ERROR]: true
};

export const MessageRole = {
	SYSTEM: 'system',
	USER: 'user',
	ASSISTANT: 'assistant'
} as const;

export type MessageRoleType = (typeof MessageRole)[keyof typeof MessageRole];

export type SpeakerType = SpeakerEnum;

export type ScheduleTypeType = ScheduleTypeEnum;

export type SubscriptionStatusType = SubscriptionStatusEnum;

export type PaymentStatusType = PaymentStatusEnum;

export const VOICES = [
	'marina',
	'dasha',
	'alena',
	'jane',
	'julia',
	'lera',
	'masha',
	'omazh',
	'ermil',
	'zahar',
	'alexander',
	'kirill',
	'anton'
] as const;
export type VoiceType = (typeof VOICES)[number];

export const FEMININE_VOICES: readonly VoiceType[] = [
	'marina',
	'dasha',
	'alena',
	'jane',
	'julia',
	'lera',
	'masha',
	'omazh'
] as const;
export const MASCULINE_VOICES: readonly VoiceType[] = ['ermil', 'zahar', 'alexander', 'kirill', 'anton'] as const;

export const STATUS_PRIORITY: Record<string, number> = {
	[CallStatus.COMPLETED]: 1,
	[CallStatus.PROCESSING]: 2,
	[CallStatus.QUEUED]: 3,
	[CallStatus.ERROR]: 4
};

export const TOKEN_SUBPROTOCOL_PREFIX = 'access_token.';
export const WS_CLOSE_AUTH_FAILED = 4001;
export const WS_CLOSE_BILLING_BLOCKED = 4003;
export const WS_CLOSE_NOT_FOUND = 4004;
export const WS_CLOSE_CALL_NOT_ACTIVE = 4010;
export const WS_CLOSE_INTERNAL_ERROR = 4500;
export const LIVE_STREAM_UNAVAILABLE_CODE = 4503;

export const APP_SUBPROTOCOL = 'alloya.v1';

export function validateCron(expression: string): boolean {
	if (!expression.trim()) return false;
	const parts = expression.trim().split(/\s+/);
	return parts.length === 5;
}

export const COMPLETED_CALL_REMOVAL_DELAY_MS = 60000;

export const DEFAULT_VOICE: VoiceType = 'marina';

export function coerceVoice(v: string | null | undefined): VoiceType {
	return (VOICES as readonly string[]).includes(v ?? '') ? (v as VoiceType) : DEFAULT_VOICE;
}

export const MAX_RECONNECT_ATTEMPTS = 5;

export const BASE_RECONNECT_DELAY_MS = 1000;

export const MAX_RECONNECT_DELAY_MS = 30000;

export const WS_HEARTBEAT_INTERVAL_MS = 15000;

export const AUDIO_OUTPUT_SAMPLE_RATE = 24000;

export const LIVE_CALL_SAMPLE_RATE = 8000;

export const PCM16_MAX_VALUE = 32768;

export type DashboardPeriod = 'week' | 'month' | 'quarter' | 'year';

export const PERIOD_DAYS: Record<DashboardPeriod, number> = {
	week: 6,
	month: 29,
	quarter: 89,
	year: 364
};

export type ChartGranularity = 'day' | 'week' | 'month';

export const PERIOD_GRANULARITY: Record<DashboardPeriod, ChartGranularity> = {
	week: 'day',
	month: 'day',
	quarter: 'week',
	year: 'month'
};

export const AUDIO_SKIP_SECONDS = 10;

export const SCROLL_AT_BOTTOM_THRESHOLD_PX = 50;

export const COPY_FEEDBACK_DURATION_MS = 2000;

export const SEARCH_DEBOUNCE_MS = 600;

export const LIVE_TIMER_INTERVAL_MS = 1000;

export const PUBLIC_API_TIMEOUT_MS = 15_000;

export const MAX_CAMPAIGN_CONTACTS = 10_000;
export const MAX_TRANSCRIPT_EMAIL_RECIPIENTS = 200;

export const KNOWLEDGE_MAX_UPLOAD_FILES = 20;
export const KNOWLEDGE_MAX_FILE_SIZE = 20 * 1024 * 1024;
export const KNOWLEDGE_ACCEPTED_FILES = '.pdf,.docx,.xlsx,.txt,.md';

export { MessageKindEnum as MessageKind } from '$lib/api/generated';

export const SELF_SERVE_CALL_PURPOSES = [CallPurpose.INFORMING, CallPurpose.SERVICE] as const;
export type SelfServeCallPurpose = (typeof SELF_SERVE_CALL_PURPOSES)[number];
