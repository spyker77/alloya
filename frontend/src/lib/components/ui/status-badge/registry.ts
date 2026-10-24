import {
	CallStatus,
	CampaignStatus,
	KnowledgeDocumentStatus,
	PaymentStatus,
	SubscriptionStatus
} from '#lib/constants.js';
import { Circle, CircleCheck, CircleDashed, CircleX, TriangleAlert } from '@lucide/svelte';
import type { IconComponent } from '#lib/types.js';
import * as m from '#lib/i18n/messages-dashboard.js';
import {
	callStatusLabel,
	campaignStatusLabel,
	paymentStatusLabel,
	subscriptionStatusLabel
} from '#lib/i18n/lookups-dashboard.js';

export type StatusVariant = 'default' | 'secondary' | 'outline' | 'success' | 'warning' | 'error';

export type StatusKind = 'call' | 'campaign' | 'subscription' | 'payment' | 'document';

const CALL: Record<string, StatusVariant> = {
	[CallStatus.SCHEDULED]: 'secondary',
	[CallStatus.QUEUED]: 'warning',
	[CallStatus.PROCESSING]: 'warning',
	[CallStatus.COMPLETED]: 'success',
	[CallStatus.CANCELLED]: 'outline',
	[CallStatus.REJECTED]: 'error',
	[CallStatus.ERROR]: 'error'
};

const CAMPAIGN: Record<string, StatusVariant> = {
	[CampaignStatus.DRAFT]: 'secondary',
	[CampaignStatus.SCHEDULED]: 'secondary',
	[CampaignStatus.RUNNING]: 'success',
	[CampaignStatus.PAUSED]: 'warning',
	[CampaignStatus.COMPLETED]: 'success',
	[CampaignStatus.STOPPED]: 'error'
};

const SUBSCRIPTION: Record<string, StatusVariant> = {
	[SubscriptionStatus.TRIALING]: 'secondary',
	[SubscriptionStatus.ACTIVE]: 'success',
	[SubscriptionStatus.PAST_DUE]: 'warning',
	[SubscriptionStatus.CANCELLED]: 'error'
};

const PAYMENT: Record<string, StatusVariant> = {
	[PaymentStatus.PENDING]: 'warning',
	[PaymentStatus.SUCCEEDED]: 'success',
	[PaymentStatus.FAILED]: 'error'
};

const DOCUMENT: Record<string, StatusVariant> = {
	[KnowledgeDocumentStatus.PROCESSING]: 'warning',
	[KnowledgeDocumentStatus.READY]: 'success',
	[KnowledgeDocumentStatus.FAILED]: 'error'
};

export const STATUS_VARIANTS: Record<StatusKind, Record<string, StatusVariant>> = {
	call: CALL,
	campaign: CAMPAIGN,
	subscription: SUBSCRIPTION,
	payment: PAYMENT,
	document: DOCUMENT
};

function documentStatusLabel(status: string): string {
	if (status === KnowledgeDocumentStatus.READY) return m.knowledge_statusready();
	if (status === KnowledgeDocumentStatus.PROCESSING) return m.knowledge_statusprocessing();
	if (status === KnowledgeDocumentStatus.FAILED) return m.knowledge_statusfailed();
	return status;
}

const LABELS: Record<StatusKind, (status: string) => string> = {
	call: callStatusLabel,
	campaign: campaignStatusLabel,
	subscription: subscriptionStatusLabel,
	payment: paymentStatusLabel,
	document: documentStatusLabel
};

export const VARIANT_ICONS: Record<StatusVariant, IconComponent> = {
	default: Circle,
	secondary: Circle,
	outline: CircleDashed,
	success: CircleCheck,
	warning: TriangleAlert,
	error: CircleX
};

export function statusVariant(kind: StatusKind, status: string): StatusVariant {
	return STATUS_VARIANTS[kind][status] ?? 'secondary';
}

export function statusLabel(kind: StatusKind, status: string): string {
	return LABELS[kind](status);
}
