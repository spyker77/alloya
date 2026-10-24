import { describe, expect, it } from 'vitest';
import {
	applicationServerKey,
	deviceParts,
	platformFor,
	pushStateFor,
	type PushEnvironment
} from '#lib/push/platform.js';

const capable: PushEnvironment = {
	hasServiceWorker: true,
	hasPushManager: true,
	hasNotification: true,
	isIos: false,
	isStandalone: false
};

describe('platformFor', () => {
	it('sends an iPhone in Safari to the install instructions even though Safari has no PushManager there', () => {
		expect(platformFor({ ...capable, isIos: true, hasPushManager: false })).toBe('ios-browser');
	});

	it('treats an installed iPhone app as ready', () => {
		expect(platformFor({ ...capable, isIos: true, isStandalone: true })).toBe('ready');
	});

	it('calls a browser without a service worker or push manager unsupported', () => {
		expect(platformFor({ ...capable, hasServiceWorker: false })).toBe('unsupported');
		expect(platformFor({ ...capable, hasPushManager: false })).toBe('unsupported');
	});
});

describe('pushStateFor', () => {
	it.each([
		['ios-browser', 'default', false, 'ios-install'],
		['unsupported', 'granted', true, 'unsupported'],
		['ready', 'denied', true, 'blocked'],
		['ready', 'granted', true, 'on'],
		['ready', 'granted', false, 'off'],
		['ready', 'default', false, 'off']
	] as const)('%s + %s + subscribed=%s → %s', (platform, permission, subscribed, expected) => {
		expect(pushStateFor(platform, permission, subscribed)).toBe(expected);
	});
});

describe('applicationServerKey', () => {
	it('decodes an unpadded urlsafe key into the 65-byte point the browser expects', () => {
		const point = new Uint8Array(65).map((_, i) => (i === 0 ? 4 : i));
		const encoded = btoa(String.fromCharCode(...point))
			.replace(/\+/g, '-')
			.replace(/\//g, '_')
			.replace(/=+$/, '');
		expect(Array.from(applicationServerKey(encoded))).toEqual(Array.from(point));
	});
});

describe('deviceParts', () => {
	it.each([
		[
			'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile/15E148 Safari/604.1',
			'Safari',
			'iPhone'
		],
		[
			'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0 Safari/537.36',
			'Chrome',
			'Mac'
		],
		['Mozilla/5.0 (Windows NT 10.0; Win64; x64) Gecko/20100101 Firefox/135.0', 'Firefox', 'Windows'],
		[
			'Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/141.0 Mobile Safari/537.36 YaBrowser/24.1',
			'Яндекс.Браузер',
			'Android'
		]
	])('names the browser and the device a person would recognise', (agent, browser, platform) => {
		expect(deviceParts(agent)).toEqual({ browser, platform });
	});

	it('guesses nothing when the agent is missing or unknown', () => {
		expect(deviceParts(null)).toEqual({ browser: null, platform: null });
		expect(deviceParts('curl/8.4.0')).toEqual({ browser: null, platform: null });
	});
});
