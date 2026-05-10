// Frontend overlay marking which payment rails are production-ready vs. coming
// soon. Mirrors `integration-status.ts` and `notification-channel-status.ts`.
// Rails NOT in this set render with the "Скоро" treatment — faded card,
// secondary "Скоро" badge replaces normal indicators, action affordances
// (forms, CTAs) suppressed.
//
// Disable a rail by removing its key from the set; re-enable by adding back.

export const READY_PAYMENT_RAILS: ReadonlySet<string> = new Set<string>(['card']);

export function isPaymentRailComingSoon(rail: string): boolean {
	return !READY_PAYMENT_RAILS.has(rail);
}
