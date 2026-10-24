import { beforeEach, describe, expect, it, vi } from 'vitest';
import { readEnvironment } from '#lib/push/platform.js';

const { mockPublicKey, mockList, mockSave, mockRemove, mockGoal } = vi.hoisted(() => ({
	mockPublicKey: vi.fn(),
	mockList: vi.fn(),
	mockSave: vi.fn(),
	mockRemove: vi.fn(),
	mockGoal: vi.fn()
}));

vi.mock('$app/env', () => ({ browser: true }));
vi.mock('#lib/api/generated/index.js', () => ({
	pushPublicKey: mockPublicKey,
	listPushSubscriptions: mockList,
	savePushSubscription: mockSave,
	removePushSubscription: mockRemove
}));
vi.mock('#lib/utils/metrika.js', () => ({
	MetrikaGoal: { AppInstalled: 'app_installed', PushEnabled: 'push_enabled', PushOpened: 'push_opened' },
	reachGoal: mockGoal
}));

function fakeSubscription(endpoint: string) {
	return {
		endpoint,
		expirationTime: null,
		toJSON: () => ({ endpoint, keys: { p256dh: 'p', auth: 'a' } }),
		unsubscribe: vi.fn(async () => true)
	};
}

function installBrowser(
	options: { permission?: NotificationPermission; existing?: ReturnType<typeof fakeSubscription> | null } = {}
) {
	let current = options.existing ?? null;
	const pushManager = {
		getSubscription: vi.fn(async () => current),
		subscribe: vi.fn(async () => (current = fakeSubscription('https://push.example/new')))
	};
	const registration = { pushManager };
	const serviceWorker = { ready: Promise.resolve(registration), addEventListener: vi.fn() };
	Object.defineProperty(globalThis, 'navigator', {
		configurable: true,
		value: { serviceWorker, userAgent: 'Chrome', maxTouchPoints: 0, clearAppBadge: vi.fn(async () => undefined) }
	});
	Object.defineProperty(globalThis, 'window', {
		configurable: true,
		value: Object.assign(globalThis, {
			PushManager: function PushManager() {},
			Notification: { permission: options.permission ?? 'default', requestPermission: vi.fn(async () => 'granted') },
			matchMedia: () => ({ matches: false }),
			addEventListener: vi.fn()
		})
	});
	(globalThis as unknown as { Notification: unknown }).Notification = (
		globalThis as unknown as { window: { Notification: unknown } }
	).window.Notification;
	(globalThis as unknown as { PushManager: unknown }).PushManager = function PushManager() {};
	return { pushManager, getCurrent: () => current };
}

describe('readEnvironment', () => {
	it('recognises an iPhone in Safari and an installed app', () => {
		const iphone = {
			navigator: { userAgent: 'iPhone Safari', platform: 'iPhone', maxTouchPoints: 5 },
			matchMedia: () => ({ matches: false })
		} as unknown as Window & typeof globalThis;
		expect(readEnvironment(iphone).isIos).toBe(true);
		expect(readEnvironment(iphone).isStandalone).toBe(false);
		const installed = {
			navigator: { userAgent: 'iPhone', platform: 'iPhone', maxTouchPoints: 5, standalone: true },
			matchMedia: () => ({ matches: false })
		} as unknown as Window & typeof globalThis;
		expect(readEnvironment(installed).isStandalone).toBe(true);
	});

	it('treats an iPad that reports itself as a Mac with touch as iOS', () => {
		const ipad = {
			navigator: { userAgent: 'Macintosh', platform: 'MacIntel', maxTouchPoints: 5 },
			matchMedia: () => ({ matches: false })
		} as unknown as Window & typeof globalThis;
		expect(readEnvironment(ipad).isIos).toBe(true);
	});
});

describe('push store', () => {
	beforeEach(() => {
		vi.resetModules();
		mockPublicKey.mockReset();
		mockList.mockReset().mockResolvedValue({ items: [] });
		mockSave.mockReset().mockResolvedValue(undefined);
		mockRemove.mockReset().mockResolvedValue(undefined);
		mockGoal.mockReset();
	});

	async function load() {
		return (await import('#lib/stores/push.svelte.js')).push;
	}

	it('enables on this device: asks permission, subscribes, uploads and reports the goal', async () => {
		installBrowser();
		mockPublicKey.mockResolvedValue({ public_key: 'BAAA' });
		mockList.mockResolvedValue({
			items: [
				{ id: '1', endpoint: 'https://push.example/new', user_agent: 'Chrome', created_at: 'x', last_used_at: null }
			]
		});
		const push = await load();
		await push.init();

		const state = await push.enable();

		expect(state).toBe('on');
		expect(mockSave).toHaveBeenCalledWith(
			expect.objectContaining({ body: expect.objectContaining({ endpoint: 'https://push.example/new' }) })
		);
		expect(mockGoal).toHaveBeenCalledWith('push_enabled');
		expect(push.state.devices).toHaveLength(1);
	});

	it('binds its window listeners once, however many times a navigation re-runs init', async () => {
		const browser = installBrowser();
		const push = await load();

		await push.init();
		await push.init();
		await push.init();

		const added = (globalThis.window.addEventListener as ReturnType<typeof vi.fn>).mock.calls.map((c) => c[0]);
		expect(added.filter((name) => name === 'beforeinstallprompt')).toHaveLength(1);
		expect(added.filter((name) => name === 'appinstalled')).toHaveLength(1);
		expect((globalThis.navigator.serviceWorker.addEventListener as ReturnType<typeof vi.fn>).mock.calls).toHaveLength(
			1
		);
		expect(browser.pushManager.subscribe).not.toHaveBeenCalled();
	});

	it('reports the server as not configured when the public key is missing', async () => {
		installBrowser();
		mockPublicKey.mockRejectedValue(new Error('404'));
		const push = await load();
		await push.init();

		await push.enable();

		expect(push.state.configured).toBe(false);
		expect(mockSave).not.toHaveBeenCalled();
	});

	it('stays off when the person refuses the permission and never uploads', async () => {
		const browser = installBrowser();
		(
			globalThis as unknown as { Notification: { requestPermission: () => Promise<string> } }
		).Notification.requestPermission = vi.fn(async () => 'denied');
		mockPublicKey.mockResolvedValue({ public_key: 'BAAA' });
		const push = await load();
		await push.init();

		const state = await push.enable();

		expect(state).toBe('blocked');
		expect(browser.pushManager.subscribe).not.toHaveBeenCalled();
		expect(mockSave).not.toHaveBeenCalled();
	});

	it('disables on this device by unsubscribing and removing the endpoint', async () => {
		const existing = fakeSubscription('https://push.example/here');
		installBrowser({ permission: 'granted', existing });
		const push = await load();
		await push.init();
		await push.loadForSettings();
		expect(push.current).toBe('on');

		await push.disableHere();

		expect(mockRemove).toHaveBeenCalledWith(
			expect.objectContaining({ body: { endpoint: 'https://push.example/here' } })
		);
		expect(existing.unsubscribe).toHaveBeenCalled();
		expect(push.current).toBe('off');
	});

	it('removes another device without touching this browser, and this device through the browser', async () => {
		const existing = fakeSubscription('https://push.example/here');
		installBrowser({ permission: 'granted', existing });
		const push = await load();
		await push.init();
		await push.loadForSettings();

		await push.removeDevice('https://push.example/other');
		expect(existing.unsubscribe).not.toHaveBeenCalled();

		await push.removeDevice('https://push.example/here');
		expect(existing.unsubscribe).toHaveBeenCalled();
		expect(push.state.endpoint).toBeNull();
	});

	it('resyncs an existing subscription after the worker reports a change', async () => {
		const existing = fakeSubscription('https://push.example/here');
		installBrowser({ permission: 'granted', existing });
		const push = await load();
		await push.init();

		await push.resync();

		expect(mockSave).toHaveBeenCalledTimes(1);
	});

	it('runs the deferred install prompt only when the browser offered one', async () => {
		installBrowser();
		const push = await load();
		await push.init();
		await push.install();
		const prompt = {
			prompt: vi.fn(async () => undefined),
			userChoice: Promise.resolve({ outcome: 'accepted' as const })
		};
		push.state.installPrompt = prompt as never;

		await push.install();

		expect(prompt.prompt).toHaveBeenCalled();
		expect(push.state.installPrompt).toBeNull();
	});
});
