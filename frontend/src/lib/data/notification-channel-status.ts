// Frontend overlay on top of the backend's notification-channel catalog.
// Mirrors `src/lib/data/integration-status.ts`. Kinds NOT in this set render
// as "Скоро" — faded row, status badge replaced with the coming-soon pill,
// connect/disable affordances suppressed.
//
// MAX is currently coming-soon: the platform locked bot creation to verified
// partners with Russian phone numbers, which we don't yet have. Re-enable by
// adding 'max' here once we have a working bot in MAX.

export const READY_CHANNELS: ReadonlySet<string> = new Set<string>(['email', 'telegram']);

export function isChannelComingSoon(kind: string): boolean {
	return !READY_CHANNELS.has(kind);
}
