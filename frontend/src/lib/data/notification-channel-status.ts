const READY_CHANNELS: ReadonlySet<string> = new Set<string>(['email', 'telegram', 'push']);

export function isChannelComingSoon(kind: string): boolean {
	return !READY_CHANNELS.has(kind);
}
