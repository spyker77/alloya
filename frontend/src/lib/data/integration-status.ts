// Providers absent from this set render as "Скоро" in the catalog.
export const READY_PROVIDERS: ReadonlySet<string> = new Set<string>();

export function isComingSoon(provider: string): boolean {
	return !READY_PROVIDERS.has(provider);
}
