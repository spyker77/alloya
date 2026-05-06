// Frontend overlay on top of the backend's provider catalog.
// `listProviders()` returns *every* integration we plan to support, but only
// some are actually wired up + tested at any given time. This set tracks the
// ones that are production-ready; everything else renders as "Скоро" in the
// dashboard catalog (faded card, badge, disabled connect action).
//
// To launch a new integration: add its provider key here and ship.

export const READY_PROVIDERS: ReadonlySet<string> = new Set<string>(['yclients']);

export function isComingSoon(provider: string): boolean {
	return !READY_PROVIDERS.has(provider);
}
