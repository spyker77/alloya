import { beforeEach, describe, expect, it } from 'vitest';

import { captureFirstTouch, clearAttribution, getRegistrationAttribution } from '$lib/utils/attribution';

const STORAGE_KEY = 'alloya_attribution';

const stored = () => JSON.parse(localStorage.getItem(STORAGE_KEY)!);

beforeEach(() => {
	localStorage.clear();
	document.cookie = '_ym_uid=; expires=Thu, 01 Jan 1970 00:00:00 GMT';
});

describe('captureFirstTouch', () => {
	it('stores ad params with landing page and timestamp', () => {
		captureFirstTouch(new URL('https://alloya.ru/solutions/clinics?yclid=123&utm_source=yandex'));
		expect(stored().yclid).toBe('123');
		expect(stored().utm_source).toBe('yandex');
		expect(stored().landing_page).toBe('/solutions/clinics');
		expect(stored().captured_at).toBeTruthy();
	});

	it('ignores organic visits (no marketing params)', () => {
		captureFirstTouch(new URL('https://alloya.ru/pricing'));
		expect(localStorage.getItem(STORAGE_KEY)).toBeNull();
	});

	it('holds the first touch and records a later ad click as the last touch', () => {
		captureFirstTouch(new URL('https://alloya.ru/?yclid=first&utm_source=yandex'));
		captureFirstTouch(new URL('https://alloya.ru/pricing?yclid=second&utm_source=vk'));
		expect(stored().yclid).toBe('first'); // first touch held
		expect(stored().utm_source).toBe('yandex');
		expect(stored().last_yclid).toBe('second'); // converting click tracked separately
		expect(stored().last_utm_source).toBe('vk');
		expect(stored().last_landing_page).toBe('/pricing');
		expect(stored().last_captured_at).toBeTruthy();
	});

	it('a third ad click replaces the last touch, never the first', () => {
		captureFirstTouch(new URL('https://alloya.ru/?yclid=first'));
		captureFirstTouch(new URL('https://alloya.ru/?yclid=second'));
		captureFirstTouch(new URL('https://alloya.ru/?yclid=third'));
		expect(stored().yclid).toBe('first');
		expect(stored().last_yclid).toBe('third');
	});

	it('captures a later ad click after an organic first visit', () => {
		captureFirstTouch(new URL('https://alloya.ru/pricing'));
		captureFirstTouch(new URL('https://alloya.ru/?yclid=adclick'));
		expect(stored().yclid).toBe('adclick');
	});

	it('an expired first touch (>90 days) is discarded — the new click starts over', () => {
		const ancient = new Date(Date.now() - 91 * 24 * 60 * 60 * 1000).toISOString();
		localStorage.setItem(STORAGE_KEY, JSON.stringify({ yclid: 'old', captured_at: ancient }));
		captureFirstTouch(new URL('https://alloya.ru/?yclid=new'));
		expect(stored().yclid).toBe('new');
		expect(stored().last_yclid).toBeUndefined(); // a fresh first touch, not a last touch on stale data
	});
});

describe('getRegistrationAttribution', () => {
	it('returns null when nothing was captured and no Metrica cookie', () => {
		expect(getRegistrationAttribution()).toBeNull();
	});

	it('returns null for an expired stored touch', () => {
		const ancient = new Date(Date.now() - 91 * 24 * 60 * 60 * 1000).toISOString();
		localStorage.setItem(STORAGE_KEY, JSON.stringify({ yclid: 'old', captured_at: ancient }));
		expect(getRegistrationAttribution()).toBeNull();
	});

	it('merges the fresh Metrica ClientID at registration time', () => {
		captureFirstTouch(new URL('https://alloya.ru/?yclid=123'));
		document.cookie = '_ym_uid=1697012345123456789';
		const attribution = getRegistrationAttribution();
		expect(attribution?.yclid).toBe('123');
		expect(attribution?.ym_client_id).toBe('1697012345123456789');
	});

	it('returns ClientID alone when the visit was organic but Metrica ran', () => {
		document.cookie = '_ym_uid=42';
		expect(getRegistrationAttribution()?.ym_client_id).toBe('42');
	});
});

describe('clearAttribution', () => {
	it('removes the stored touch', () => {
		captureFirstTouch(new URL('https://alloya.ru/?yclid=123'));
		clearAttribution();
		expect(localStorage.getItem(STORAGE_KEY)).toBeNull();
	});
});
