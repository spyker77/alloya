export interface SliderRange {
	min: number;
	max: number;
	step: number;
	default: number;
}

export interface VerticalLossConfig {
	missedPerWeek: SliderRange;
	avgCheck: SliderRange; // ₽
	bookingShare: number; // 0..1
}

export const LOSS = {
	WEEKS_PER_MONTH: 4.33,
	ANCHOR_PRICE: 9_900, // cheapest plan (Росток), monthly — the payback anchor
	BAND_LOW: 0.7 // conservative multiplier on bookingShare for the low end of the range
} as const;

export interface MonthlyLoss {
	low: number;
	high: number;
}

export function computeMonthlyLoss(missedPerWeek: number, avgCheck: number, bookingShare: number): MonthlyLoss {
	const recoverable = missedPerWeek * LOSS.WEEKS_PER_MONTH * bookingShare;
	return {
		low: Math.round(recoverable * LOSS.BAND_LOW * avgCheck),
		high: Math.round(recoverable * avgCheck)
	};
}

export function paybackClients(avgCheck: number): number {
	if (avgCheck <= 0) return 0;
	return Math.max(1, Math.ceil(LOSS.ANCHOR_PRICE / avgCheck));
}
