import type {
	AnsweredByEnum,
	BuiltinToolEnum,
	CallDirectionEnum,
	CallOutcomeEnum,
	CallStatusEnum,
	CampaignStatusEnum,
	EndCallReasonEnum,
	FirstMessageModeEnum,
	InvoiceStatusEnum,
	KnowledgeDocumentStatusEnum,
	LanguageEnum as LanguageEnumGen,
	LegalEntityProfileStatusEnum,
	LegalFormEnum,
	PaymentProviderEnum,
	PaymentStatusEnum,
	ScheduleTypeEnum,
	SentimentEnum,
	SpeakerEnum,
	SubscriptionStatusEnum,
	VoicemailActionEnum,
	WebsiteSourceStatusEnum,
	WorkspaceRoleEnum
} from '$lib/api/generated';

// Call Status
export const CallStatus = {
	SCHEDULED: 'scheduled',
	QUEUED: 'queued',
	PROCESSING: 'processing',
	COMPLETED: 'completed',
	CANCELLED: 'cancelled',
	ERROR: 'error'
} as const satisfies Record<string, CallStatusEnum>;

export type CallStatusType = CallStatusEnum;

// Call Direction
export const CallDirection = {
	OUTGOING: 'outgoing',
	INCOMING: 'incoming'
} as const satisfies Record<string, CallDirectionEnum>;

export type CallDirectionType = CallDirectionEnum;

// Language - covers every language an AI assistant can speak on calls.
export const Language = {
	EN: 'en',
	RU: 'ru'
} as const satisfies Record<string, LanguageEnumGen>;

export type LanguageType = LanguageEnumGen;

// Message Role (for LLM-style conversation messages). Frontend-only —
// the backend uses ``SpeakerEnum`` for persisted call transcripts.
export const MessageRole = {
	SYSTEM: 'system',
	USER: 'user',
	ASSISTANT: 'assistant'
} as const;

export type MessageRoleType = (typeof MessageRole)[keyof typeof MessageRole];

// Speaker (for call transcript messages)
export const Speaker = {
	CALLER: 'caller',
	ASSISTANT: 'assistant',
	TOOL_CALL: 'tool_call',
	SYSTEM: 'system'
} as const satisfies Record<string, SpeakerEnum>;

export type SpeakerType = SpeakerEnum;

// Sentiment
export const Sentiment = {
	POSITIVE: 'positive',
	NEUTRAL: 'neutral',
	NEGATIVE: 'negative'
} as const satisfies Record<string, SentimentEnum>;

export type SentimentType = SentimentEnum;

// End Call Reason
export const EndCallReason = {
	USER_HANGUP: 'user_hangup',
	ASSISTANT_HANGUP: 'assistant_hangup',
	MAX_DURATION_REACHED: 'max_duration_reached',
	SILENCE_TIMEOUT: 'silence_timeout',
	ERROR: 'error',
	VOICEMAIL_DETECTED: 'voicemail_detected',
	ASSISTANT_REQUEST: 'assistant_request',
	HEARTBEAT_TIMEOUT: 'heartbeat_timeout',
	UNKNOWN: 'unknown'
} as const satisfies Record<string, EndCallReasonEnum>;

export type EndCallReasonType = EndCallReasonEnum;

// Campaign Status
export const CampaignStatus = {
	DRAFT: 'draft',
	SCHEDULED: 'scheduled',
	RUNNING: 'running',
	PAUSED: 'paused',
	COMPLETED: 'completed',
	STOPPED: 'stopped'
} as const satisfies Record<string, CampaignStatusEnum>;

export type CampaignStatusType = CampaignStatusEnum;

// Schedule Type
export const ScheduleType = {
	IMMEDIATE: 'immediate',
	SCHEDULED: 'scheduled',
	RECURRING: 'recurring'
} as const satisfies Record<string, ScheduleTypeEnum>;

export type ScheduleTypeType = ScheduleTypeEnum;

// Knowledge Document Status
export const KnowledgeDocumentStatus = {
	PROCESSING: 'processing',
	READY: 'ready',
	FAILED: 'failed'
} as const satisfies Record<string, KnowledgeDocumentStatusEnum>;

export type KnowledgeDocumentStatusType = KnowledgeDocumentStatusEnum;

// Website Source Status
export const WebsiteSourceStatus = {
	IDLE: 'idle',
	CRAWLING: 'crawling',
	FAILED: 'failed'
} as const satisfies Record<string, WebsiteSourceStatusEnum>;

export type WebsiteSourceStatusType = WebsiteSourceStatusEnum;

// Workspace Role
export const WorkspaceRole = {
	OWNER: 'owner',
	ADMIN: 'admin',
	MEMBER: 'member',
	VIEWER: 'viewer'
} as const satisfies Record<string, WorkspaceRoleEnum>;

export type WorkspaceRoleType = WorkspaceRoleEnum;

// First Message Mode
export const FirstMessageMode = {
	ASSISTANT_SPEAKS_FIRST: 'assistant-speaks-first',
	USER_SPEAKS_FIRST: 'user-speaks-first'
} as const satisfies Record<string, FirstMessageModeEnum>;

export type FirstMessageModeType = FirstMessageModeEnum;

// Voicemail Action
export const VoicemailAction = {
	HANGUP: 'hangup',
	LEAVE_MESSAGE: 'leave_message',
	CONTINUE: 'continue'
} as const satisfies Record<string, VoicemailActionEnum>;

export type VoicemailActionType = VoicemailActionEnum;

// Builtin Tool
export const BuiltinTool = {
	TRANSFER: 'transfer',
	DTMF: 'dtmf',
	SMS: 'sms',
	SCHEDULE_CALLBACK: 'schedule_callback',
	SEND_NOTIFICATION_EMAIL: 'send_notification_email'
} as const satisfies Record<string, BuiltinToolEnum>;

export type BuiltinToolType = BuiltinToolEnum;

// Subscription Status — the backend only emits 4 states; the previous
// ``EXPIRED`` entry was dead code (no backend path produced it).
export const SubscriptionStatus = {
	TRIALING: 'trialing',
	ACTIVE: 'active',
	PAST_DUE: 'past_due',
	CANCELLED: 'cancelled'
} as const satisfies Record<string, SubscriptionStatusEnum>;

export type SubscriptionStatusType = SubscriptionStatusEnum;

// Payment Status
export const PaymentStatus = {
	PENDING: 'pending',
	SUCCEEDED: 'succeeded',
	FAILED: 'failed',
	REFUNDED: 'refunded'
} as const satisfies Record<string, PaymentStatusEnum>;

export type PaymentStatusType = PaymentStatusEnum;

export const InvoiceStatus = {
	FINALIZED: 'finalized',
	VOIDED: 'voided'
} as const satisfies Record<string, InvoiceStatusEnum>;

export type InvoiceStatusType = InvoiceStatusEnum;

// Payment Provider — `bank_transfer` covers wire-transfer billing for
// Russian legal entities.
export const PaymentProvider = {
	CLOUDPAYMENTS: 'cloudpayments',
	BEPAID: 'bepaid',
	BANK_TRANSFER: 'bank_transfer'
} as const satisfies Record<string, PaymentProviderEnum>;

export type PaymentProviderType = PaymentProviderEnum;

// Legal Form — organisational-legal form of a Russian legal entity.
export const LegalForm = {
	LLC: 'llc', // ООО
	IP: 'ip', // ИП (Индивидуальный предприниматель)
	JSC: 'jsc', // АО / ПАО
	NONPROFIT: 'nonprofit' // НКО, фонд, АНО
} as const satisfies Record<string, LegalFormEnum>;

export type LegalFormType = LegalFormEnum;

// Legal Entity Profile Status
export const LegalEntityProfileStatus = {
	DRAFT: 'draft',
	INVOICE_REQUESTED: 'invoice_requested',
	INVOICED: 'invoiced',
	PAID: 'paid'
} as const satisfies Record<string, LegalEntityProfileStatusEnum>;

export type LegalEntityProfileStatusType = LegalEntityProfileStatusEnum;

export const BillingPlanTier = {
	SPROUT: 'sprout',
	TREE: 'tree',
	OASIS: 'oasis'
} as const;

export type BillingPlanTierType = (typeof BillingPlanTier)[keyof typeof BillingPlanTier];

// AnsweredBy — who picked up the phone.
export const AnsweredBy = {
	HUMAN: 'human',
	MACHINE_START: 'machine_start',
	MACHINE_END_BEEP: 'machine_end_beep',
	MACHINE_END_SILENCE: 'machine_end_silence',
	FAX: 'fax',
	UNKNOWN: 'unknown'
} as const satisfies Record<string, AnsweredByEnum>;

export type AnsweredByType = AnsweredByEnum;

export const CallOutcome = {
	RESOLVED: 'resolved', // goal achieved (booked, confirmed, resolved, etc.)
	PARTIAL: 'partial', // progress, follow-up pending
	UNRESOLVED: 'unresolved', // couldn't complete
	NO_CONNECTION: 'no_connection', // no answer, busy, voicemail, invalid number
	ERROR: 'error' // technical failure / timeout
} as const satisfies Record<string, CallOutcomeEnum>;

export type CallOutcomeType = CallOutcomeEnum;

// Badge variants mapping (covers both call and campaign statuses)
export const StatusBadgeVariant: Record<
	string,
	'default' | 'secondary' | 'destructive' | 'outline' | 'success' | 'warning'
> = {
	// Call statuses
	[CallStatus.SCHEDULED]: 'secondary',
	[CallStatus.QUEUED]: 'warning',
	[CallStatus.PROCESSING]: 'warning',
	[CallStatus.COMPLETED]: 'success',
	[CallStatus.CANCELLED]: 'outline',
	[CallStatus.ERROR]: 'destructive',
	// Campaign statuses (shared values like 'scheduled'/'completed' are covered above)
	[CampaignStatus.RUNNING]: 'success',
	[CampaignStatus.PAUSED]: 'warning',
	[CampaignStatus.STOPPED]: 'destructive',
	[CampaignStatus.DRAFT]: 'secondary',
	[SubscriptionStatus.TRIALING]: 'secondary',
	[SubscriptionStatus.ACTIVE]: 'success',
	[SubscriptionStatus.PAST_DUE]: 'warning',
	// Payment statuses
	[PaymentStatus.PENDING]: 'warning',
	[PaymentStatus.SUCCEEDED]: 'success',
	[PaymentStatus.FAILED]: 'destructive',
	[PaymentStatus.REFUNDED]: 'outline'
} as const;

// Helper to get badge variant from status (works for both call and campaign)
export function getStatusBadgeVariant(
	status: string
): 'default' | 'secondary' | 'destructive' | 'outline' | 'success' | 'warning' {
	return StatusBadgeVariant[status] ?? 'secondary';
}

// Available voices for OpenAI Realtime API
export const VOICES = [
	'alloy',
	'ash',
	'ballad',
	'cedar',
	'coral',
	'echo',
	'marin',
	'sage',
	'shimmer',
	'verse',
	// Yandex voices (Russian-optimized).
	'marina',
	'dasha',
	'alena',
	'jane',
	'julia',
	'lera',
	'masha',
	'omazh',
	'filipp',
	'ermil',
	'zahar',
	'alexander',
	'kirill',
	'anton'
] as const;
export type VoiceType = (typeof VOICES)[number];

// Available realtime models.  Adding a model here + in backend MODEL_REGISTRY
// is all that's needed to support a new model across the platform.
export const MODELS = [
	{ id: 'gpt-realtime-1.5', deprecated: false },
	{ id: 'gemini-3.1-flash-live-preview', deprecated: false },
	{ id: 'speech-realtime-250923', deprecated: false }
] as const;
export type ModelType = (typeof MODELS)[number]['id'];

// Status priority for sorting (completed > processing > queued > error)
export const STATUS_PRIORITY: Record<string, number> = {
	[CallStatus.COMPLETED]: 1,
	[CallStatus.PROCESSING]: 2,
	[CallStatus.QUEUED]: 3,
	[CallStatus.ERROR]: 4
};

export const TOKEN_SUBPROTOCOL_PREFIX = 'access_token.';
export const APP_SUBPROTOCOL = 'alloya.v1';

export function validateCron(expression: string): boolean {
	if (!expression.trim()) return false;
	const parts = expression.trim().split(/\s+/);
	return parts.length === 5;
}

export const COMPLETED_CALL_REMOVAL_DELAY_MS = 60000;

import type { VadModeEnum, OpenAiVoiceEnum, GeminiVoiceEnum, YandexVoiceEnum, LanguageEnum } from '$lib/api/generated';

export type VoiceEnum = OpenAiVoiceEnum | GeminiVoiceEnum | YandexVoiceEnum;

export const DEFAULT_VAD_MODE: VadModeEnum = 'medium';

export const DEFAULT_SILENCE_TIMEOUT_SECONDS = 30;

export const DEFAULT_MAX_DURATION_SECONDS = 300;

export const DEFAULT_TEMPERATURE = 0.7;

export const DEFAULT_VOICE: VoiceEnum = 'alloy';

export const DEFAULT_MODEL = 'gpt-realtime-1.5';

export const DEFAULT_LANGUAGE: LanguageEnum = 'ru';

export const MAX_RECONNECT_ATTEMPTS = 5;

export const BASE_RECONNECT_DELAY_MS = 1000;

export const MAX_RECONNECT_DELAY_MS = 30000;

export const WS_HEARTBEAT_INTERVAL_MS = 15000;

export const AUDIO_SAMPLE_RATE = 24000;

export const LIVE_CALL_SAMPLE_RATE = 8000;

export const PCM16_MAX_VALUE = 32768;

export const PERIOD_DAYS: Record<string, number> = {
	'7d': 6,
	'30d': 29,
	'90d': 89,
	week: 6,
	month: 29,
	quarter: 89,
	year: 364
};

export type DashboardPeriod = 'week' | 'month' | 'quarter' | 'year';

export type ChartGranularity = 'day' | 'week' | 'month';

export const PERIOD_GRANULARITY: Record<DashboardPeriod, ChartGranularity> = {
	week: 'day',
	month: 'day',
	quarter: 'week',
	year: 'month'
};

export type LegacyChartPeriod = '7d' | '30d' | '90d';
export const LEGACY_PERIOD_GRANULARITY: Record<LegacyChartPeriod, ChartGranularity> = {
	'7d': 'day',
	'30d': 'week',
	'90d': 'month'
};

export const AUDIO_SKIP_SECONDS = 10;

export const SCROLL_AT_BOTTOM_THRESHOLD_PX = 50;

export const COPY_FEEDBACK_DURATION_MS = 2000;

export const SEARCH_DEBOUNCE_MS = 300;

export const MOOD_CURVE_TAIL_THRESHOLD = 0.99;

export const LIVE_TIMER_INTERVAL_MS = 1000;

export const PUBLIC_API_TIMEOUT_MS = 15_000;

export const TEST_CALL_SUCCESS_RESET_MS = 30_000;
