import { describe, it, expect } from 'vitest';
import { PARTNER_TIERS, PARTNER_PROJECTOR_RANGE, qualifiedTierKey } from '#lib/data/partner-tiers.js';
import { PRICING_TIERS } from '#lib/data/pricing.js';
import * as mWebsite from '#lib/i18n/messages-website.js';
import * as mLegal from '#lib/i18n/messages-legal.js';

const m = { ...mWebsite, ...mLegal };

describe('PARTNER_TIERS', () => {
	it('contains exactly 3 tiers', () => {
		expect(PARTNER_TIERS).toHaveLength(3);
	});

	it('has correct tier keys in order', () => {
		expect(PARTNER_TIERS.map((t) => t.key)).toEqual(['consultant', 'integrator', 'strategist']);
	});

	it('has ascending share %', () => {
		for (let i = 1; i < PARTNER_TIERS.length; i++) {
			expect(PARTNER_TIERS[i].share).toBeGreaterThan(PARTNER_TIERS[i - 1].share);
		}
	});

	it('has ascending Active MRR thresholds', () => {
		for (let i = 1; i < PARTNER_TIERS.length; i++) {
			expect(PARTNER_TIERS[i].threshold).toBeGreaterThan(PARTNER_TIERS[i - 1].threshold);
		}
	});

	it('share is a fraction in (0, 1)', () => {
		for (const t of PARTNER_TIERS) {
			expect(t.share).toBeGreaterThan(0);
			expect(t.share).toBeLessThan(1);
		}
	});

	it('first tier has zero threshold (instant qualification)', () => {
		expect(PARTNER_TIERS[0].threshold).toBe(0);
	});

	it('matches Partner Agreement §4 (10/20/30 split, 100k/1M MRR floors)', () => {
		const consultant = PARTNER_TIERS[0];
		expect(consultant.share).toBe(0.1);
		expect(consultant.threshold).toBe(0);

		const integrator = PARTNER_TIERS[1];
		expect(integrator.share).toBe(0.2);
		expect(integrator.threshold).toBe(100_000);

		const strategist = PARTNER_TIERS[2];
		expect(strategist.share).toBe(0.3);
		expect(strategist.threshold).toBe(1_000_000);
	});

	it('every tier has a bg-arc-* color token', () => {
		for (const t of PARTNER_TIERS) {
			expect(t.color).toMatch(/^bg-arc-\d+$/);
		}
	});
});

describe('qualifiedTierKey', () => {
	it.each([
		[0, 'consultant', 'zero MRR (just registered)'],
		[1, 'consultant', 'first ruble'],
		[99_999, 'consultant', 'one ruble below Integrator threshold'],
		[100_000, 'integrator', 'exactly at Integrator threshold'],
		[100_001, 'integrator', 'one ruble above Integrator threshold'],
		[500_000, 'integrator', 'mid-Integrator band'],
		[999_999, 'integrator', 'one ruble below Strategist threshold'],
		[1_000_000, 'strategist', 'exactly at Strategist threshold'],
		[5_000_000, 'strategist', 'projector slider max'],
		[100_000_000, 'strategist', 'far above any realistic MRR']
	])('MRR %d ₽ → %s tier (%s)', (mrr, expectedKey) => {
		expect(qualifiedTierKey(mrr)).toBe(expectedKey);
	});

	it('is monotonic — higher MRR never downgrades the qualified tier', () => {
		const samples = [0, 50_000, 100_000, 500_000, 999_999, 1_000_000, 2_000_000];
		const ranks = samples.map((mrr) => PARTNER_TIERS.findIndex((t) => t.key === qualifiedTierKey(mrr)));
		for (let i = 1; i < ranks.length; i++) {
			expect(ranks[i]).toBeGreaterThanOrEqual(ranks[i - 1]);
		}
	});
});

describe('PARTNER_PROJECTOR_RANGE', () => {
	const R = PARTNER_PROJECTOR_RANGE;

	it('has valid clients range (min < max, positive step, default in range)', () => {
		expect(R.CLIENTS_MIN).toBeLessThan(R.CLIENTS_MAX);
		expect(R.CLIENTS_STEP).toBeGreaterThan(0);
		expect(R.CLIENTS_DEFAULT).toBeGreaterThanOrEqual(R.CLIENTS_MIN);
		expect(R.CLIENTS_DEFAULT).toBeLessThanOrEqual(R.CLIENTS_MAX);
	});

	it('has valid ARPU range (min < max, positive step, default in range)', () => {
		expect(R.ARPU_MIN).toBeLessThan(R.ARPU_MAX);
		expect(R.ARPU_STEP).toBeGreaterThan(0);
		expect(R.ARPU_DEFAULT).toBeGreaterThanOrEqual(R.ARPU_MIN);
		expect(R.ARPU_DEFAULT).toBeLessThanOrEqual(R.ARPU_MAX);
	});

	it('clients range is evenly divisible by step', () => {
		expect((R.CLIENTS_MAX - R.CLIENTS_MIN) % R.CLIENTS_STEP).toBe(0);
	});

	it('ARPU range is evenly divisible by step', () => {
		expect((R.ARPU_MAX - R.ARPU_MIN) % R.ARPU_STEP).toBe(0);
	});

	it('ARPU floor is at least the cheapest pricing tier', () => {
		const cheapestMonthly = Math.min(...PRICING_TIERS.map((t) => t.monthlyPrice));
		expect(R.ARPU_MIN).toBeGreaterThanOrEqual(cheapestMonthly);
		expect(R.ARPU_MAX).toBe(PRICING_TIERS[2].monthlyPrice);
		expect(R.ARPU_DEFAULT).toBe(PRICING_TIERS[1].monthlyPrice);
	});

	it('default sliders land at or above the Integrator threshold', () => {
		const defaultMrr = R.CLIENTS_DEFAULT * R.ARPU_DEFAULT;
		const integrator = PARTNER_TIERS[1];
		expect(defaultMrr).toBeGreaterThanOrEqual(integrator.threshold);
	});

	it('max sliders comfortably exceed the Strategist threshold', () => {
		const maxMrr = R.CLIENTS_MAX * R.ARPU_MAX;
		const strategist = PARTNER_TIERS[2];
		expect(maxMrr).toBeGreaterThan(strategist.threshold * 2);
	});
});

describe('Agreement & marketing copy aligns with tier data', () => {
	const formatRu = (n: number) => String(n).replace(/\B(?=(\d{3})+(?!\d))/g, ' ');

	it('agreement раздел 4 mentions every tier share', () => {
		const tiersContent = m.website_legal_partneragreement_tiers_content();
		for (const t of PARTNER_TIERS) {
			expect(tiersContent).toContain(`${Math.round(t.share * 100)}%`);
		}
	});

	it('agreement раздел 4 mentions both gated thresholds', () => {
		const tiersContent = m.website_legal_partneragreement_tiers_content();
		for (const t of PARTNER_TIERS.filter((tier) => tier.threshold > 0)) {
			expect(tiersContent).toContain(formatRu(t.threshold));
		}
	});

	it('partners meta description advertises the top-tier share', () => {
		const top = PARTNER_TIERS[PARTNER_TIERS.length - 1];
		expect(m.website_partners_meta_description()).toContain(`${Math.round(top.share * 100)}%`);
	});

	it('track requirement strings reference matching MRR thresholds', () => {
		const integrator = PARTNER_TIERS.find((t) => t.key === 'integrator')!;
		const strategist = PARTNER_TIERS.find((t) => t.key === 'strategist')!;
		expect(m.website_partners_track_integrator_requirement()).toContain(formatRu(integrator.threshold));
		expect(m.website_partners_track_strategist_requirement()).toContain(formatRu(strategist.threshold));
	});

	it('margin floor clause (6.1.1) cites the 10% floor', () => {
		expect(m.website_legal_partneragreement_compensation_content()).toContain('10%');
	});
});
