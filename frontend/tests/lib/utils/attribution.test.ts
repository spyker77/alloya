import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { page } from '$app/state';

import { captureFirstTouch, clearAttribution, getRegistrationAttribution } from '#lib/utils/attribution.js';

const STORAGE_KEY = 'alloya_attribution';
const NOW = new Date('2026-09-08T12:00:00Z');
const DAY = 24 * 60 * 60 * 1000;

const stored = () => JSON.parse(localStorage.getItem(STORAGE_KEY)!);

beforeEach(() => {
	vi.useFakeTimers();
	vi.setSystemTime(NOW);
	vi.spyOn(document, 'referrer', 'get').mockReturnValue('');
	localStorage.clear();
	document.cookie = '_ym_uid=; expires=Thu, 01 Jan 1970 00:00:00 GMT';
});

afterEach(() => vi.useRealTimers());

describe('captureFirstTouch', () => {
	it('stores ad params with landing page and timestamp', () => {
		const url: typeof page.url = new URL('https://alloya.ru/solutions/clinics?yclid=123&utm_source=yandex');
		const original = url.href;
		captureFirstTouch(url);
		expect(stored().yclid).toBe('123');
		expect(stored().utm_source).toBe('yandex');
		expect(stored().landing_page).toBe('/solutions/clinics');
		expect(stored().captured_at).toBeTruthy();
		expect(url.href).toBe(original);
	});

	it('records the first entry without inventing a source when the referrer is missing', () => {
		captureFirstTouch(new URL('https://alloya.ru/pricing'));
		expect(stored()).toEqual({ landing_page: '/pricing', captured_at: NOW.toISOString() });
	});

	it('holds the first touch and records a later ad click as the last touch', () => {
		captureFirstTouch(new URL('https://alloya.ru/?yclid=first&utm_source=yandex'));
		captureFirstTouch(new URL('https://alloya.ru/pricing?yclid=second&utm_source=vk'));
		expect(stored().yclid).toBe('first');
		expect(stored().utm_source).toBe('yandex');
		expect(stored().last_yclid).toBe('second');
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

	it('keeps the first direct entry when an ad click arrives later', () => {
		captureFirstTouch(new URL('https://alloya.ru/pricing'));
		captureFirstTouch(new URL('https://alloya.ru/?yclid=adclick'));
		expect(stored().yclid).toBeUndefined();
		expect(stored().landing_page).toBe('/pricing');
		expect(stored().last_yclid).toBe('adclick');
		expect(stored().last_paid_yclid).toBe('adclick');
	});

	it('an expired first touch (>90 days) is discarded — the new click starts over', () => {
		const ancient = new Date(Date.now() - 91 * 24 * 60 * 60 * 1000).toISOString();
		localStorage.setItem(STORAGE_KEY, JSON.stringify({ yclid: 'old', captured_at: ancient }));
		captureFirstTouch(new URL('https://alloya.ru/?yclid=new'));
		expect(stored().yclid).toBe('new');
		expect(stored().last_yclid).toBe('new');
	});

	it.each([
		['https://yandex.ru/search/?text=personal+query', 'yandex.ru'],
		['https://www.google.com/search?q=personal+query', 'www.google.com'],
		['https://chatgpt.com/c/private-conversation?email=person@example.com', 'chatgpt.com'],
		['https://www.perplexity.ai/search/private-question#answer', 'www.perplexity.ai'],
		['https://unknown.example/person/private?token=secret', 'unknown.example'],
		['https://user:secret@partner.example:8443/customer/123?phone=123', 'partner.example']
	])('records only the host of a referral from %s', (referrer, host) => {
		vi.spyOn(document, 'referrer', 'get').mockReturnValue(referrer);
		captureFirstTouch(new URL('https://alloya.ru/platform?untracked=private#fragment'));
		expect(stored()).toEqual({
			referrer: host,
			landing_page: '/platform',
			captured_at: NOW.toISOString(),
			last_referrer: host,
			last_landing_page: '/platform',
			last_captured_at: NOW.toISOString()
		});
	});

	it.each([
		'',
		'https://alloya.ru/platform?private=1',
		'https://www.alloya.ru/',
		'not a url',
		'file:///private',
		'javascript:alert(1)'
	])('does not replace attribution on a return with referrer %s', (referrer) => {
		captureFirstTouch(new URL('https://alloya.ru/?yclid=paid&utm_campaign=original'));
		const first = stored();
		vi.setSystemTime(NOW.getTime() + DAY);
		vi.spyOn(document, 'referrer', 'get').mockReturnValue(referrer);
		captureFirstTouch(new URL('https://alloya.ru/register'));
		expect(stored()).toEqual(first);
	});

	it('replaces the complete last non-direct touch while retaining independent paid-click matches', () => {
		vi.spyOn(document, 'referrer', 'get').mockReturnValue('https://yandex.ru/search?text=private');
		captureFirstTouch(new URL('https://alloya.ru/platform'));
		vi.spyOn(document, 'referrer', 'get').mockReturnValue('');
		captureFirstTouch(new URL('https://alloya.ru/?yclid=paid-y&gclid=paid-g&utm_source=ad&utm_campaign=sale'));
		vi.setSystemTime(NOW.getTime() + DAY);
		vi.spyOn(document, 'referrer', 'get').mockReturnValue('https://chatgpt.com/c/private');
		captureFirstTouch(new URL('https://alloya.ru/pricing'));
		expect(stored()).toEqual({
			referrer: 'yandex.ru',
			landing_page: '/platform',
			captured_at: NOW.toISOString(),
			last_referrer: 'chatgpt.com',
			last_landing_page: '/pricing',
			last_captured_at: new Date(NOW.getTime() + DAY).toISOString(),
			last_paid_yclid: 'paid-y',
			last_paid_gclid: 'paid-g'
		});
	});

	it('does not carry stale campaign tags or referrers into a later tagged visit', () => {
		captureFirstTouch(new URL('https://alloya.ru/'));
		vi.spyOn(document, 'referrer', 'get').mockReturnValue('https://partner.example/');
		captureFirstTouch(new URL('https://alloya.ru/?yclid=y&utm_campaign=sale&utm_medium=cpc'));
		vi.spyOn(document, 'referrer', 'get').mockReturnValue('');
		captureFirstTouch(new URL('https://alloya.ru/pricing?utm_source=newsletter'));
		expect(stored()).toEqual({
			landing_page: '/',
			captured_at: NOW.toISOString(),
			last_utm_source: 'newsletter',
			last_landing_page: '/pricing',
			last_captured_at: NOW.toISOString(),
			last_paid_yclid: 'y'
		});
	});

	it('keeps explicit tags alongside the observed host without reclassifying either', () => {
		vi.spyOn(document, 'referrer', 'get').mockReturnValue('https://chatgpt.com/');
		captureFirstTouch(new URL('https://alloya.ru/?utm_source=partner&utm_medium=email'));
		expect(stored()).toMatchObject({ utm_source: 'partner', utm_medium: 'email', referrer: 'chatgpt.com' });
	});

	it('does not mistake a lookalike hostname for an internal referral', () => {
		vi.spyOn(document, 'referrer', 'get').mockReturnValue('https://alloya.ru.evil.example/');
		captureFirstTouch(new URL('https://alloya.ru/'));
		expect(stored().referrer).toBe('alloya.ru.evil.example');
	});

	it('bounds tags to API limits and omits untracked query parameters', () => {
		const long = 'x'.repeat(2000);
		captureFirstTouch(
			new URL(`https://alloya.ru/${long}?yclid=${long}&gclid=${long}&utm_source=${long}&email=private`)
		);
		expect(stored().yclid).toHaveLength(64);
		expect(stored().gclid).toHaveLength(128);
		expect(stored().utm_source).toHaveLength(255);
		expect(stored().landing_page).toHaveLength(1024);
		expect(stored().last_landing_page).toHaveLength(1024);
		expect(stored().email).toBeUndefined();
	});

	it('bounds Unicode campaign tags without splitting characters or handing off invalid legacy strings', () => {
		const campaign = 'a'.repeat(254) + '😀offer';
		captureFirstTouch(new URL(`https://alloya.ru/?utm_campaign=${encodeURIComponent(campaign)}`));
		expect(stored().utm_campaign).toBe('a'.repeat(254) + '😀');
		localStorage.setItem(STORAGE_KEY, JSON.stringify({ captured_at: NOW.toISOString(), utm_campaign: '\ud83d' }));
		expect(getRegistrationAttribution()?.utm_campaign).toBe('\ufffd');
	});

	it('expires the entire acquisition window without extending it on later touches', () => {
		captureFirstTouch(new URL('https://alloya.ru/?yclid=first'));
		vi.setSystemTime(NOW.getTime() + 89 * DAY);
		captureFirstTouch(new URL('https://alloya.ru/?yclid=recent'));
		vi.setSystemTime(NOW.getTime() + 90 * DAY);
		expect(getRegistrationAttribution()?.yclid).toBe('first');
		vi.setSystemTime(NOW.getTime() + 90 * DAY + 1);
		expect(getRegistrationAttribution()).toBeNull();
		captureFirstTouch(new URL('https://alloya.ru/pricing'));
		expect(stored()).toEqual({ landing_page: '/pricing', captured_at: new Date().toISOString() });
	});

	it.each(['{broken', 'null', '[]', '"string"', '{"captured_at":"invalid"}', '{"captured_at":"2099-01-01"}'])(
		'replaces unusable storage %s on the next entry',
		(raw) => {
			localStorage.setItem(STORAGE_KEY, raw);
			captureFirstTouch(new URL('https://alloya.ru/?yclid=new'));
			expect(stored().yclid).toBe('new');
			expect(stored().captured_at).toBe(NOW.toISOString());
		}
	);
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

	it('sanitizes legacy storage and retains its paid click during an organic return', () => {
		localStorage.setItem(
			STORAGE_KEY,
			JSON.stringify({
				yclid: 'first',
				last_yclid: 'last',
				referrer: 'https://yandex.ru/search?text=private',
				landing_page: '/pricing?email=private#secret',
				last_landing_page: '/platform?token=secret',
				captured_at: NOW.toISOString(),
				last_captured_at: NOW.toISOString(),
				unknown: 'private'
			})
		);
		expect(getRegistrationAttribution()).toEqual({
			yclid: 'first',
			last_yclid: 'last',
			last_paid_yclid: 'last',
			referrer: 'yandex.ru',
			landing_page: '/pricing',
			last_landing_page: '/platform',
			captured_at: NOW.toISOString(),
			last_captured_at: NOW.toISOString()
		});
		vi.spyOn(document, 'referrer', 'get').mockReturnValue('https://chatgpt.com/');
		captureFirstTouch(new URL('https://alloya.ru/'));
		expect(stored().last_yclid).toBeUndefined();
		expect(stored().last_paid_yclid).toBe('last');
		expect(stored().referrer).toBe('yandex.ru');
	});

	it('keeps the Metrica handoff when storage is unavailable', () => {
		document.cookie = '_ym_uid=42';
		vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
			throw new Error('blocked');
		});
		vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
			throw new Error('blocked');
		});
		vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => {
			throw new Error('blocked');
		});
		expect(() => captureFirstTouch(new URL('https://alloya.ru/'))).not.toThrow();
		expect(getRegistrationAttribution()).toEqual({ ym_client_id: '42' });
		expect(() => clearAttribution()).not.toThrow();
	});

	it('keeps attribution when the Metrica cookie is malformed', () => {
		captureFirstTouch(new URL('https://alloya.ru/?yclid=123'));
		document.cookie = '_ym_uid=%broken';
		expect(getRegistrationAttribution()?.yclid).toBe('123');
		expect(getRegistrationAttribution()?.ym_client_id).toBeUndefined();
	});
});

describe('clearAttribution', () => {
	it('removes the stored touch', () => {
		captureFirstTouch(new URL('https://alloya.ru/?yclid=123'));
		clearAttribution();
		expect(localStorage.getItem(STORAGE_KEY)).toBeNull();
	});
});
