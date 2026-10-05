import { PRICING_TIERS } from './pricing';

export type PartnerTierKey = 'consultant' | 'integrator' | 'strategist';

export interface PartnerTier {
	key: PartnerTierKey;
	share: number;
	threshold: number;
	color: string;
}

export const PARTNER_TIERS: readonly PartnerTier[] = [
	{ key: 'consultant', share: 0.1, threshold: 0, color: 'bg-arc-1' },
	{ key: 'integrator', share: 0.2, threshold: 100_000, color: 'bg-arc-2' },
	{ key: 'strategist', share: 0.3, threshold: 1_000_000, color: 'bg-arc-4' }
] as const;

export const PARTNER_PROJECTOR_RANGE = {
	CLIENTS_MIN: 1,
	CLIENTS_MAX: 100,
	CLIENTS_STEP: 1,
	CLIENTS_DEFAULT: 10,
	ARPU_MIN: PRICING_TIERS[0].monthlyPrice,
	ARPU_MAX: PRICING_TIERS[2].monthlyPrice,
	ARPU_STEP: 100,
	ARPU_DEFAULT: PRICING_TIERS[1].monthlyPrice
} as const;

export const STARTER_BONUS_PCT = 0.1;
export const STARTER_BONUS_MONTHS = 3;

export function qualifiedTierKey(monthlyInflow: number): PartnerTierKey {
	for (let i = PARTNER_TIERS.length - 1; i >= 0; i--) {
		if (monthlyInflow >= PARTNER_TIERS[i].threshold) return PARTNER_TIERS[i].key;
	}
	return PARTNER_TIERS[0].key;
}
