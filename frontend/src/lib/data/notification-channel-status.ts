// MAX gated to verified partners with Russian numbers; re-add 'max' here once we have a bot.
export const READY_CHANNELS: ReadonlySet<string> = new Set<string>(['email', 'telegram']);

export function isChannelComingSoon(kind: string): boolean {
	return !READY_CHANNELS.has(kind);
}
