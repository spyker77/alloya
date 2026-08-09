import type {
	CallStatusEnum,
	PaymentStatusEnum,
	ScheduleTypeEnum,
	SpeakerEnum,
	SubscriptionStatusEnum
} from '$lib/api/generated';

import {
	CallDirectionEnum as CallDirection,
	CallStatusEnum as CallStatus,
	CampaignStatusEnum as CampaignStatus,
	FirstMessageModeEnum as FirstMessageMode,
	KnowledgeDocumentStatusEnum as KnowledgeDocumentStatus,
	PaymentStatusEnum as PaymentStatus,
	ScheduleTypeEnum as ScheduleType,
	SentimentEnum as Sentiment,
	SpeakerEnum as Speaker,
	SubscriptionStatusEnum as SubscriptionStatus,
	WorkspaceRoleEnum as WorkspaceRole
} from '$lib/api/generated';

export {
	CallDirection,
	CallStatus,
	CampaignStatus,
	FirstMessageMode,
	KnowledgeDocumentStatus,
	PaymentStatus,
	ScheduleType,
	Sentiment,
	Speaker,
	SubscriptionStatus,
	WorkspaceRole
};

export type CallStatusType = CallStatusEnum;

// Frontend-only; backend persists transcripts via SpeakerEnum.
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

// `bank_transfer` covers wire-transfer billing for Russian legal entities.

export const BillingPlanTier = {
	SPROUT: 'sprout',
	TREE: 'tree',
	OASIS: 'oasis'
} as const;

export type BillingPlanTierType = (typeof BillingPlanTier)[keyof typeof BillingPlanTier];

export const StatusBadgeVariant: Record<string, 'default' | 'secondary' | 'outline' | 'success' | 'warning' | 'error'> =
	{
		[CallStatus.SCHEDULED]: 'secondary',
		[CallStatus.QUEUED]: 'warning',
		[CallStatus.PROCESSING]: 'warning',
		[CallStatus.COMPLETED]: 'success',
		[CallStatus.CANCELLED]: 'outline',
		[CallStatus.REJECTED]: 'error',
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

// Yandex-only: realtime runs on Yandex; OpenAI voices intentionally absent from picker.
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

// Gender split (mirrors the backend catalog) — groups the voice gallery.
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

// Legacy OpenAI voices can survive on older assistants — coerce so Select isn't blank.
export function coerceVoice(v: string | null | undefined): VoiceType {
	return (VOICES as readonly string[]).includes(v ?? '') ? (v as VoiceType) : DEFAULT_VOICE;
}

export const MAX_RECONNECT_ATTEMPTS = 5;

export const BASE_RECONNECT_DELAY_MS = 1000;

export const MAX_RECONNECT_DELAY_MS = 30000;

export const WS_HEARTBEAT_INTERVAL_MS = 15000;

// Browser ↔ Yandex realtime: symmetric 24kHz in/out (matches backend session config).
// 24kHz chosen empirically — same perceptual quality as 44.1kHz for speech, half the bandwidth,
// ~170ms faster TTF, matches Yandex TTS native ~22kHz output range.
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

export const MOOD_CURVE_TAIL_THRESHOLD = 0.99;

export const LIVE_TIMER_INTERVAL_MS = 1000;

export const PUBLIC_API_TIMEOUT_MS = 15_000;

export const MAX_CAMPAIGN_CONTACTS = 10_000;

export { MessageKindEnum as MessageKind } from '$lib/api/generated';
