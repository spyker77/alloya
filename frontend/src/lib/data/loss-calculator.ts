import { ENTRY_PRICE } from './pricing';

export interface SliderRange {
	min: number;
	max: number;
	step: number;
	default: number;
}

export interface VerticalLossConfig {
	missedPerMonth: SliderRange;
	avgCheck: SliderRange;
	bookingShare: number;
}

export const MISSED_CALLS_CALCULATOR: VerticalLossConfig = {
	missedPerMonth: { min: 10, max: 300, step: 5, default: 60 },
	avgCheck: { min: 500, max: 50000, step: 500, default: 3000 },
	bookingShare: 0.5
};

export const LOSS = {
	ANCHOR_PRICE: ENTRY_PRICE,
	BAND_LOW: 0.7
} as const;

export interface MonthlyLoss {
	low: number;
	high: number;
}

export function computeMonthlyLoss(missedPerMonth: number, avgCheck: number, bookingShare: number): MonthlyLoss {
	const recoverable = missedPerMonth * bookingShare;
	return {
		low: Math.round(recoverable * LOSS.BAND_LOW * avgCheck),
		high: Math.round(recoverable * avgCheck)
	};
}

export function paybackClients(avgCheck: number): number {
	if (avgCheck <= 0) return 0;
	return Math.max(1, Math.ceil(LOSS.ANCHOR_PRICE / avgCheck));
}
