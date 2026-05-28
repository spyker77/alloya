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

export const CallStatus = {
	SCHEDULED: 'scheduled',
	QUEUED: 'queued',
	PROCESSING: 'processing',
	COMPLETED: 'completed',
	CANCELLED: 'cancelled',
	ERROR: 'error'
} as const satisfies Record<string, CallStatusEnum>;

export type CallStatusType = CallStatusEnum;

export const CallDirection = {
	OUTGOING: 'outgoing',
	INCOMING: 'incoming'
} as const satisfies Record<string, CallDirectionEnum>;

export type CallDirectionType = CallDirectionEnum;

export const Language = {
	EN: 'en',
	RU: 'ru'
} as const satisfies Record<string, LanguageEnumGen>;

export type LanguageType = LanguageEnumGen;

// Frontend-only; backend persists transcripts via SpeakerEnum.
export const MessageRole = {
	SYSTEM: 'system',
	USER: 'user',
	ASSISTANT: 'assistant'
} as const;

export type MessageRoleType = (typeof MessageRole)[keyof typeof MessageRole];

export const Speaker = {
	CALLER: 'caller',
	ASSISTANT: 'assistant',
	TOOL_CALL: 'tool_call',
	SYSTEM: 'system'
} as const satisfies Record<string, SpeakerEnum>;

export type SpeakerType = SpeakerEnum;

export const Sentiment = {
	POSITIVE: 'positive',
	NEUTRAL: 'neutral',
	NEGATIVE: 'negative'
} as const satisfies Record<string, SentimentEnum>;

export type SentimentType = SentimentEnum;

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

export const CampaignStatus = {
	DRAFT: 'draft',
	SCHEDULED: 'scheduled',
	RUNNING: 'running',
	PAUSED: 'paused',
	COMPLETED: 'completed',
	STOPPED: 'stopped'
} as const satisfies Record<string, CampaignStatusEnum>;

export type CampaignStatusType = CampaignStatusEnum;

export const ScheduleType = {
	IMMEDIATE: 'immediate',
	SCHEDULED: 'scheduled',
	RECURRING: 'recurring'
} as const satisfies Record<string, ScheduleTypeEnum>;

export type ScheduleTypeType = ScheduleTypeEnum;

export const KnowledgeDocumentStatus = {
	PROCESSING: 'processing',
	READY: 'ready',
	FAILED: 'failed'
} as const satisfies Record<string, KnowledgeDocumentStatusEnum>;

export type KnowledgeDocumentStatusType = KnowledgeDocumentStatusEnum;

export const WebsiteSourceStatus = {
	IDLE: 'idle',
	CRAWLING: 'crawling',
	FAILED: 'failed'
} as const satisfies Record<string, WebsiteSourceStatusEnum>;

export type WebsiteSourceStatusType = WebsiteSourceStatusEnum;

export const WorkspaceRole = {
	OWNER: 'owner',
	ADMIN: 'admin',
	MEMBER: 'member',
	VIEWER: 'viewer'
} as const satisfies Record<string, WorkspaceRoleEnum>;

export type WorkspaceRoleType = WorkspaceRoleEnum;

export const FirstMessageMode = {
	ASSISTANT_SPEAKS_FIRST: 'assistant-speaks-first',
	USER_SPEAKS_FIRST: 'user-speaks-first'
} as const satisfies Record<string, FirstMessageModeEnum>;

export type FirstMessageModeType = FirstMessageModeEnum;

export const VoicemailAction = {
	HANGUP: 'hangup',
	LEAVE_MESSAGE: 'leave_message',
	CONTINUE: 'continue'
} as const satisfies Record<string, VoicemailActionEnum>;

export type VoicemailActionType = VoicemailActionEnum;

export const BuiltinTool = {
	TRANSFER: 'transfer',
	DTMF: 'dtmf',
	SMS: 'sms',
	SCHEDULE_CALLBACK: 'schedule_callback',
	SEND_NOTIFICATION_EMAIL: 'send_notification_email'
} as const satisfies Record<string, BuiltinToolEnum>;

export type BuiltinToolType = BuiltinToolEnum;

export const SubscriptionStatus = {
	TRIALING: 'trialing',
	ACTIVE: 'active',
	PAST_DUE: 'past_due',
	CANCELLED: 'cancelled'
} as const satisfies Record<string, SubscriptionStatusEnum>;

export type SubscriptionStatusType = SubscriptionStatusEnum;

export const PaymentStatus = {
	PENDING: 'pending',
	SUCCEEDED: 'succeeded',
	FAILED: 'failed'
} as const satisfies Record<string, PaymentStatusEnum>;

export type PaymentStatusType = PaymentStatusEnum;

export const InvoiceStatus = {
	FINALIZED: 'finalized',
	VOIDED: 'voided'
} as const satisfies Record<string, InvoiceStatusEnum>;

export type InvoiceStatusType = InvoiceStatusEnum;

// `bank_transfer` covers wire-transfer billing for Russian legal entities.
export const PaymentProvider = {
	CLOUDPAYMENTS: 'cloudpayments',
	BEPAID: 'bepaid',
	BANK_TRANSFER: 'bank_transfer'
} as const satisfies Record<string, PaymentProviderEnum>;

export type PaymentProviderType = PaymentProviderEnum;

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

export const StatusBadgeVariant: Record<string, 'default' | 'secondary' | 'outline' | 'success' | 'warning' | 'error'> =
	{
		[CallStatus.SCHEDULED]: 'secondary',
		[CallStatus.QUEUED]: 'warning',
		[CallStatus.PROCESSING]: 'warning',
		[CallStatus.COMPLETED]: 'success',
		[CallStatus.CANCELLED]: 'outline',
		[CallStatus.ERROR]: 'error',
		// 'scheduled'/'completed' campaign statuses share Call values above.
		[CampaignStatus.RUNNING]: 'success',
		[CampaignStatus.PAUSED]: 'warning',
		[CampaignStatus.STOPPED]: 'error',
		[CampaignStatus.DRAFT]: 'secondary',
		[SubscriptionStatus.TRIALING]: 'secondary',
		[SubscriptionStatus.ACTIVE]: 'success',
		[SubscriptionStatus.PAST_DUE]: 'warning',
		[PaymentStatus.PENDING]: 'warning',
		[PaymentStatus.SUCCEEDED]: 'success',
		[PaymentStatus.FAILED]: 'error'
	} as const;

export function getStatusBadgeVariant(
	status: string
): 'default' | 'secondary' | 'outline' | 'success' | 'warning' | 'error' {
	return StatusBadgeVariant[status] ?? 'secondary';
}

// Yandex-only: realtime runs on Yandex; OpenAI/Gemini voices intentionally absent from picker.
export const VOICES = [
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

// OpenAI/Gemini live in backend MODEL_REGISTRY for eval only; UI offers Yandex.
export const MODELS = [{ id: 'speech-realtime-260528', deprecated: false }] as const;
export type ModelType = (typeof MODELS)[number]['id'];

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

export const DEFAULT_VOICE: VoiceType = 'marina';

// Legacy OpenAI/Gemini voices can survive on older assistants — coerce so Select isn't blank.
export function coerceVoice(v: string | null | undefined): VoiceType {
	return (VOICES as readonly string[]).includes(v ?? '') ? (v as VoiceType) : DEFAULT_VOICE;
}

export const DEFAULT_MODEL = 'speech-realtime-260528';

export const DEFAULT_LANGUAGE: LanguageEnum = 'ru';

export const MAX_RECONNECT_ATTEMPTS = 5;

export const BASE_RECONNECT_DELAY_MS = 1000;

export const MAX_RECONNECT_DELAY_MS = 30000;

export const WS_HEARTBEAT_INTERVAL_MS = 15000;

// Browser ↔ Yandex realtime: symmetric 24kHz in/out (matches backend session config).
// 24kHz chosen empirically — same perceptual quality as 44.1kHz for speech, half the bandwidth,
// ~170ms faster TTF, matches Yandex TTS native ~22kHz output range.
export const AUDIO_INPUT_SAMPLE_RATE = 24000;
export const AUDIO_OUTPUT_SAMPLE_RATE = 24000;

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
