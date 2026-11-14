import { describe, expect, it } from 'vitest';

import {
	STATUS_VARIANTS,
	VARIANT_ICONS,
	statusVariant,
	type StatusKind
} from '#lib/components/ui/status-badge/index.js';
import {
	CallStatus,
	CampaignStatus,
	IntegrationStatus,
	KnowledgeDocumentStatus,
	PaymentStatus,
	SubscriptionStatus
} from '#lib/constants.js';

const ENUMS: Record<StatusKind, Record<string, string>> = {
	call: CallStatus,
	campaign: CampaignStatus,
	subscription: SubscriptionStatus,
	payment: PaymentStatus,
	document: KnowledgeDocumentStatus,
	integration: IntegrationStatus
};

describe('status badge registry', () => {
	it.each(Object.keys(ENUMS) as StatusKind[])('covers every %s status the API can send', (kind) => {
		const missing = Object.values(ENUMS[kind]).filter((status) => !(status in STATUS_VARIANTS[kind]));

		expect(missing).toEqual([]);
	});

	it('never dresses a status in the solid danger red', () => {
		const all = Object.values(STATUS_VARIANTS).flatMap((table) => Object.values(table));

		expect(all).not.toContain('destructive');
	});

	it('gives every terminal failure the same weight across domains', () => {
		expect(statusVariant('call', CallStatus.ERROR)).toBe('error');
		expect(statusVariant('payment', PaymentStatus.FAILED)).toBe('error');
		expect(statusVariant('document', KnowledgeDocumentStatus.FAILED)).toBe('error');
		expect(statusVariant('campaign', CampaignStatus.STOPPED)).toBe('error');
	});

	it('agrees with itself on success across domains', () => {
		expect(statusVariant('call', CallStatus.COMPLETED)).toBe('success');
		expect(statusVariant('payment', PaymentStatus.SUCCEEDED)).toBe('success');
		expect(statusVariant('document', KnowledgeDocumentStatus.READY)).toBe('success');
		expect(statusVariant('subscription', SubscriptionStatus.ACTIVE)).toBe('success');
	});
});

describe('variant icons', () => {
	it('gives every variant an icon so no status badge renders bare', () => {
		const variants = new Set(Object.values(STATUS_VARIANTS).flatMap((table) => Object.values(table)));
		for (const variant of variants) {
			expect(VARIANT_ICONS[variant]).toBeDefined();
		}
	});
});
