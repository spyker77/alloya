import type { page } from '$app/state';
import type { WorkspaceAttribution } from '#lib/api/generated/index.js';

const STORAGE_KEY = 'alloya_attribution';
export const PARAM_LIMITS = {
	yclid: 64,
	gclid: 128,
	utm_source: 255,
	utm_medium: 255,
	utm_campaign: 255,
	utm_content: 255,
	utm_term: 255
};
const FIRST_TOUCH_TTL_MS = 90 * 24 * 60 * 60 * 1000;

type StoredAttribution = Partial<Record<keyof WorkspaceAttribution, string>>;
type TrackedParam = keyof typeof PARAM_LIMITS;

function boundedValue(value: string, limit: number): string {
	return Array.from(value.toWellFormed()).slice(0, limit).join('');
}

function referrerHost(value: unknown): string | undefined {
	if (typeof value !== 'string' || !value) return undefined;
	try {
		const url = new URL(value.includes('://') ? value : `https://${value}`);
		if (!['http:', 'https:'].includes(url.protocol) || url.hostname.length > 253) return undefined;
		return url.hostname;
	} catch {
		return undefined;
	}
}

function landingPath(value: unknown): string | undefined {
	if (typeof value !== 'string' || !value.startsWith('/') || value.startsWith('//')) return undefined;
	return boundedValue(value.split(/[?#]/, 1)[0], 1024);
}

function readFreshTouch(): StoredAttribution | null {
	try {
		const raw = localStorage.getItem(STORAGE_KEY);
		if (!raw) return null;
		const stored = JSON.parse(raw);
		const capturedAt = typeof stored?.captured_at === 'string' ? Date.parse(stored.captured_at) : NaN;
		const age = Date.now() - capturedAt;
		if (!Number.isFinite(age) || age < 0 || age > FIRST_TOUCH_TTL_MS) {
			clearAttribution();
			return null;
		}
		const touch: StoredAttribution = { captured_at: new Date(capturedAt).toISOString() };
		for (const [name, limit] of Object.entries(PARAM_LIMITS)) {
			const param = name as TrackedParam;
			for (const key of [param, `last_${param}`] as const) {
				if (typeof stored[key] === 'string' && stored[key]) touch[key] = boundedValue(stored[key], limit);
			}
		}
		for (const key of ['referrer', 'last_referrer'] as const) {
			const host = referrerHost(stored[key]);
			if (host) touch[key] = host;
		}
		for (const key of ['landing_page', 'last_landing_page'] as const) {
			const path = landingPath(stored[key]);
			if (path) touch[key] = path;
		}
		const lastCapturedAt = typeof stored.last_captured_at === 'string' ? Date.parse(stored.last_captured_at) : NaN;
		if (lastCapturedAt >= capturedAt && lastCapturedAt <= Date.now()) {
			touch.last_captured_at = new Date(lastCapturedAt).toISOString();
		}
		for (const param of ['yclid', 'gclid'] as const) {
			const value = stored[`last_paid_${param}`] ?? touch[`last_${param}`] ?? touch[param];
			if (typeof value === 'string' && value) touch[`last_paid_${param}`] = boundedValue(value, PARAM_LIMITS[param]);
		}
		return touch;
	} catch {
		clearAttribution();
		return null;
	}
}

export function captureFirstTouch(url: typeof page.url): void {
	if (typeof window === 'undefined') return;
	try {
		const params: StoredAttribution = {};
		for (const [name, limit] of Object.entries(PARAM_LIMITS)) {
			const value = url.searchParams.get(name);
			if (value) params[name as TrackedParam] = boundedValue(value, limit);
		}
		const host = referrerHost(document.referrer);
		const referrer = host?.replace(/^www\./, '') === url.hostname.replace(/^www\./, '') ? undefined : host;
		const attributable = Boolean(referrer || Object.keys(params).length);
		const entry: StoredAttribution = {
			...params,
			...(referrer ? { referrer } : {}),
			landing_page: landingPath(url.pathname),
			captured_at: new Date().toISOString()
		};
		const existing = readFreshTouch();
		let touch = existing ?? entry;
		if (attributable) {
			touch = Object.fromEntries(
				Object.entries(touch).filter(([key]) => !key.startsWith('last_') || key.startsWith('last_paid_'))
			);
			Object.assign(touch, Object.fromEntries(Object.entries(entry).map(([key, value]) => [`last_${key}`, value])));
			for (const param of ['yclid', 'gclid'] as const) {
				if (params[param]) touch[`last_paid_${param}`] = params[param];
			}
		}
		localStorage.setItem(STORAGE_KEY, JSON.stringify(touch));
	} catch {}
}

function ymClientId(): string | undefined {
	try {
		const match = document.cookie.match(/(?:^|; )_ym_uid=([^;]+)/);
		return match ? boundedValue(decodeURIComponent(match[1]), 32) : undefined;
	} catch {
		return undefined;
	}
}

export function getRegistrationAttribution(): WorkspaceAttribution | null {
	if (typeof window === 'undefined') return null;
	const base: StoredAttribution = readFreshTouch() ?? {};
	const clientId = ymClientId();
	if (clientId) base.ym_client_id = clientId;
	return Object.keys(base).length > 0 ? base : null;
}

export function clearAttribution(): void {
	try {
		localStorage.removeItem(STORAGE_KEY);
	} catch {}
}
