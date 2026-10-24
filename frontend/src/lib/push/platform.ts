import { DEVICE_BROWSERS, DEVICE_PLATFORMS } from '#lib/data/device-names.js';

export type PushPlatform = 'unsupported' | 'ios-browser' | 'ready';

export type PushEnvironment = {
	hasServiceWorker: boolean;
	hasPushManager: boolean;
	hasNotification: boolean;
	isIos: boolean;
	isStandalone: boolean;
};

export function readEnvironment(win: Window & typeof globalThis): PushEnvironment {
	const nav = win.navigator;
	const ua = nav.userAgent ?? '';
	const iosDevice = /iPhone|iPad|iPod/.test(ua) || (nav.platform === 'MacIntel' && (nav.maxTouchPoints ?? 0) > 1);
	const standalone =
		win.matchMedia?.('(display-mode: standalone)').matches === true ||
		(nav as Navigator & { standalone?: boolean }).standalone === true;
	return {
		hasServiceWorker: 'serviceWorker' in nav,
		hasPushManager: 'PushManager' in win,
		hasNotification: 'Notification' in win,
		isIos: iosDevice,
		isStandalone: standalone
	};
}

export function platformFor(env: PushEnvironment): PushPlatform {
	if (env.isIos && !env.isStandalone) return 'ios-browser';
	if (!env.hasServiceWorker || !env.hasPushManager || !env.hasNotification) return 'unsupported';
	return 'ready';
}

export type PushState = 'unsupported' | 'ios-install' | 'blocked' | 'off' | 'on';

export function pushStateFor(
	platform: PushPlatform,
	permission: NotificationPermission | null,
	subscribedHere: boolean
): PushState {
	if (platform === 'ios-browser') return 'ios-install';
	if (platform === 'unsupported') return 'unsupported';
	if (permission === 'denied') return 'blocked';
	return subscribedHere ? 'on' : 'off';
}

export function applicationServerKey(base64url: string): Uint8Array<ArrayBuffer> {
	const padded = base64url + '='.repeat((4 - (base64url.length % 4)) % 4);
	const raw = atob(padded.replace(/-/g, '+').replace(/_/g, '/'));
	const bytes = new Uint8Array(new ArrayBuffer(raw.length));
	for (let i = 0; i < raw.length; i += 1) bytes[i] = raw.charCodeAt(i);
	return bytes;
}

export type DeviceParts = { browser: string | null; platform: string | null };

export function deviceParts(userAgent: string | null | undefined): DeviceParts {
	if (!userAgent) return { browser: null, platform: null };
	return {
		browser: DEVICE_BROWSERS.find(([pattern]) => pattern.test(userAgent))?.[1] ?? null,
		platform: DEVICE_PLATFORMS.find(([pattern]) => pattern.test(userAgent))?.[1] ?? null
	};
}
