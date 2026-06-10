import type { WorkspaceAttribution } from '$lib/api/generated';

const STORAGE_KEY = 'alloya_attribution';
const TRACKED_PARAMS = ['yclid', 'gclid', 'utm_source', 'utm_medium', 'utm_campaign', 'utm_content', 'utm_term'];
const FIRST_TOUCH_TTL_MS = 90 * 24 * 60 * 60 * 1000;

type StoredAttribution = Record<string, string>;

function readFreshTouch(): StoredAttribution | null {
	const raw = localStorage.getItem(STORAGE_KEY);
	if (!raw) return null;
	const stored: StoredAttribution = JSON.parse(raw);
	const capturedAt = Date.parse(stored.captured_at ?? '');
	if (!capturedAt || Date.now() - capturedAt > FIRST_TOUCH_TTL_MS) {
		localStorage.removeItem(STORAGE_KEY); // expired — the next ad click becomes a new first touch
		return null;
	}
	return stored;
}

function adParams(url: URL): StoredAttribution | null {
	const params: StoredAttribution = {};
	for (const name of TRACKED_PARAMS) {
		const value = url.searchParams.get(name);
		if (value) params[name] = value.slice(0, 255);
	}
	return Object.keys(params).length > 0 ? params : null;
}

export function captureFirstTouch(url: URL): void {
	if (typeof window === 'undefined') return;
	try {
		const params = adParams(url);
		if (!params) return; // organic visit — nothing to attribute
		const existing = readFreshTouch();
		const touch = existing
			? {
					// first touch held; the new click becomes/replaces the last touch
					...existing,
					...Object.fromEntries(Object.entries(params).map(([k, v]) => [`last_${k}`, v])),
					last_landing_page: url.pathname,
					last_captured_at: new Date().toISOString()
				}
			: {
					...params,
					referrer: document.referrer || undefined,
					landing_page: url.pathname,
					captured_at: new Date().toISOString()
				};
		localStorage.setItem(STORAGE_KEY, JSON.stringify(touch));
	} catch {
		// Storage unavailable (private mode, quota) — attribution is best-effort, never break the page.
	}
}

function ymClientId(): string | undefined {
	// _ym_uid is set by the Metrica script when it isn't blocked — the recommended offline-conversion key.
	const match = document.cookie.match(/(?:^|; )_ym_uid=([^;]+)/);
	return match ? decodeURIComponent(match[1]).slice(0, 32) : undefined;
}

export function getRegistrationAttribution(): WorkspaceAttribution | null {
	if (typeof window === 'undefined') return null;
	try {
		const base: StoredAttribution = readFreshTouch() ?? {};
		const clientId = ymClientId(); // read at registration time — the freshest ClientID
		if (clientId) base.ym_client_id = clientId;
		return Object.keys(base).length > 0 ? (base as WorkspaceAttribution) : null;
	} catch {
		return null;
	}
}

export function clearAttribution(): void {
	try {
		localStorage.removeItem(STORAGE_KEY);
	} catch {
		// ignore
	}
}
