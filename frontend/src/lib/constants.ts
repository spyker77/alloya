/**
 * Named constants mirroring backend enums. Each block uses
 * ``as const satisfies Record<string, <GeneratedEnum>>`` so backend drift
 * fails the build. Frontend-only enums omit ``satisfies``.
 */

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

// ============================================
// Billing — mirrors backend/src/enums/billing.py
// ============================================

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

// Invoice Status — intentionally minimal: invoices are generated as an
// atomic side-effect of a successful renewal/plan-change, so there is no
// draft stage. VOIDED is reserved for future refund/chargeback flows.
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

// Billing Plan Tier — backend tier column is free-form ``str``, not an
// enum (ops can launch bespoke plans without a code change). No
// ``satisfies`` clause; this mirror covers the slugs the UI understands.
export const BillingPlanTier = {
	SPROUT: 'sprout',
	TREE: 'tree',
	OASIS: 'oasis'
} as const;

export type BillingPlanTierType = (typeof BillingPlanTier)[keyof typeof BillingPlanTier];

// ============================================
// Call metadata — mirrors backend/src/enums/telephony.py
// ============================================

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

// CallOutcome — 5 coarse buckets. Free-text detail lives in
// ``Call.outcome_summary``, structured extraction in
// ``Call.outcome_extracted_data``.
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
	// Subscription statuses (``CANCELLED`` shares the literal ``'cancelled'``
	// with ``CallStatus.CANCELLED`` above — the ``outline`` variant from
	// there applies to both; no separate entry needed.)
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

// ============================================
// Assistant Configuration Options
// ============================================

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

// ============================================
// WebSocket Subprotocols
// ============================================

export const TOKEN_SUBPROTOCOL_PREFIX = 'access_token.';
export const APP_SUBPROTOCOL = 'alloya.v1';

// ============================================
// Shared Validators
// ============================================

/** Basic cron expression validation (5 space-separated parts). */
export function validateCron(expression: string): boolean {
	if (!expression.trim()) return false;
	const parts = expression.trim().split(/\s+/);
	return parts.length === 5;
}

// ============================================
// Timing Constants
// ============================================

/** Delay before removing a completed call from the live dashboard (ms) */
export const COMPLETED_CALL_REMOVAL_DELAY_MS = 60000;

// ============================================
// Default Configuration Values
// ============================================

// Defaults are typed against the generated enums so consumers that assign
// them into ``$state()`` inherit the narrow enum type. The literal values
// must stay in sync with the backend's voice-provider enums — the cast is
// safe because the backend rejects anything outside the enum at validation.
import type { VadModeEnum, OpenAiVoiceEnum, GeminiVoiceEnum, YandexVoiceEnum, LanguageEnum } from '$lib/api/generated';

/** Any valid realtime voice across the supported providers. */
export type VoiceEnum = OpenAiVoiceEnum | GeminiVoiceEnum | YandexVoiceEnum;

/** Default VAD mode for voice AI */
export const DEFAULT_VAD_MODE: VadModeEnum = 'medium';

/** Default silence timeout in seconds */
export const DEFAULT_SILENCE_TIMEOUT_SECONDS = 30;

/** Default maximum call duration in seconds (5 minutes) */
export const DEFAULT_MAX_DURATION_SECONDS = 300;

/** Default temperature for LLM */
export const DEFAULT_TEMPERATURE = 0.7;

/** Default voice for new assistants */
export const DEFAULT_VOICE: VoiceEnum = 'alloy';

/** Default model for new assistants */
export const DEFAULT_MODEL = 'gpt-realtime-1.5';

/** Default language for new assistants */
export const DEFAULT_LANGUAGE: LanguageEnum = 'ru';

// ============================================
// WebSocket Constants
// ============================================

/** Maximum number of WebSocket reconnection attempts */
export const MAX_RECONNECT_ATTEMPTS = 5;

/** Base delay between WebSocket reconnection attempts (ms) */
export const BASE_RECONNECT_DELAY_MS = 1000;

/** Maximum delay between WebSocket reconnection attempts (ms) */
export const MAX_RECONNECT_DELAY_MS = 30000;

/** WebSocket heartbeat interval in ms — keeps connection alive through proxies */
export const WS_HEARTBEAT_INTERVAL_MS = 15000;

// ============================================
// Audio Constants
// ============================================

/** Audio sample rate for realtime voice / playground (Hz) */
export const AUDIO_SAMPLE_RATE = 24000;

/** Audio sample rate for live call monitoring (Hz) — Twilio telephony format */
export const LIVE_CALL_SAMPLE_RATE = 8000;

/** Maximum PCM16 sample value for normalization */
export const PCM16_MAX_VALUE = 32768;

// ============================================
// Chart / Analytics Constants
// ============================================

/** Day offsets for dashboard period calculations (period label → days to subtract).
   The dashboard page-level selector uses ``week`` / ``month`` / ``quarter`` /
   ``year``; chart-only legacy keys (``7d`` / ``30d`` / ``90d``) remain for
   any callers still on the per-card pattern. */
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

/** Bucket size for chart bars and X-axis labels. Subset of the API's
   ``GranularityEnum`` (which also has ``hour``) — the chart never plots
   hourly buckets, so we narrow the domain at the UI boundary. */
export type ChartGranularity = 'day' | 'week' | 'month';

/** Map a dashboard period to the appropriate chart granularity so we don't
   render 365 daily bars for the year view. Bar/label format is driven by
   this granularity, not by the period name. */
export const PERIOD_GRANULARITY: Record<DashboardPeriod, ChartGranularity> = {
	week: 'day',
	month: 'day',
	quarter: 'week',
	year: 'month'
};

/** Legacy ``7d/30d/90d`` selector (still used on the assistant detail page).
   Kept as the SSOT mapping so the API call and the chart prop stay in sync —
   previously this lived inline as a ternary, which was the same class of bug
   that hit the dashboard chart. */
export type LegacyChartPeriod = '7d' | '30d' | '90d';
export const LEGACY_PERIOD_GRANULARITY: Record<LegacyChartPeriod, ChartGranularity> = {
	'7d': 'day',
	'30d': 'week',
	'90d': 'month'
};

// ============================================
// UI Component Constants
// ============================================

/** Audio player skip forward/back duration in seconds */
export const AUDIO_SKIP_SECONDS = 10;

/** Scroll threshold (px) to detect "at bottom" in message list */
export const SCROLL_AT_BOTTOM_THRESHOLD_PX = 50;

/** Duration of copy-to-clipboard feedback toast in ms */
export const COPY_FEEDBACK_DURATION_MS = 2000;

/** Fraction threshold to extend mood curve to end (synthetic tail) */
export const MOOD_CURVE_TAIL_THRESHOLD = 0.99;

/** Live call timer update interval in ms */
export const LIVE_TIMER_INTERVAL_MS = 1000;

// ============================================
// Website / Public API Constants
// ============================================

/** Timeout for public API calls (demo call, contact form) in ms */
export const PUBLIC_API_TIMEOUT_MS = 15_000;

/** Auto-reset delay after successful demo call in ms */
export const TEST_CALL_SUCCESS_RESET_MS = 30_000;
