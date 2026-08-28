// Mirrors Partner Agreement §4 and backend COMMISSION_SCHEDULES (src/services/partner_tier.py, minor units / %) —
// keep all three in sync when the agreement bumps. Thresholds here are in RUBLES for display.

export type PartnerTierKey = 'consultant' | 'integrator' | 'strategist';

export interface PartnerTier {
	key: PartnerTierKey;
	share: number; // 0..1
	threshold: number; // ₽ Active MRR
	color: string; // bg-arc-* token
	featured: boolean; // visual emphasis on track-card grid
}

export const PARTNER_TIERS: readonly PartnerTier[] = [
	{ key: 'consultant', share: 0.1, threshold: 0, color: 'bg-arc-1', featured: false },
	{ key: 'integrator', share: 0.2, threshold: 100_000, color: 'bg-arc-2', featured: false },
	{ key: 'strategist', share: 0.3, threshold: 1_000_000, color: 'bg-arc-4', featured: true }
] as const;

export const PARTNER_PROJECTOR_RANGE = {
	CLIENTS_MIN: 1,
	CLIENTS_MAX: 100,
	CLIENTS_STEP: 1,
	CLIENTS_DEFAULT: 10,
	ARPU_MIN: 9_900,
	ARPU_MAX: 99_000,
	ARPU_STEP: 100,
	ARPU_DEFAULT: 29_900
} as const;

// Starter bonus per Partner Agreement раздел 4.5 — applies to Консультант/Интегратор only.
export const STARTER_BONUS_PCT = 0.1;
export const STARTER_BONUS_MONTHS = 3;

export function qualifiedTierKey(monthlyInflow: number): PartnerTierKey {
	for (let i = PARTNER_TIERS.length - 1; i >= 0; i--) {
		if (monthlyInflow >= PARTNER_TIERS[i].threshold) return PARTNER_TIERS[i].key;
	}
	return PARTNER_TIERS[0].key;
}
