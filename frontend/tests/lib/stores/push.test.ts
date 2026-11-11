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

	it('keeps a successful enrollment when the follow-up device list fails', async () => {
		installBrowser({ permission: 'granted' });
		mockPublicKey.mockResolvedValue({ public_key: 'BAAA' });
		mockList.mockRejectedValue(new Error('list unavailable'));
		const push = await load();
		await push.init();
		expect(await push.enable()).toBe('on');
		expect(push.state.endpoint).toBe('https://push.example/new');
		expect(push.state.busy).toBe(false);
		await push.loadForSettings();
		expect(push.current).toBe('on');
		expect(mockSave).toHaveBeenCalledTimes(1);
		expect(mockGoal).toHaveBeenCalledWith('push_enabled');
	});

	it('loads device settings without querying native push before permission or after revocation', async () => {
		const browser = installBrowser();
		const devices = [{ id: 'other', endpoint: 'https://push.example/other' }];
		mockList.mockResolvedValue({ items: devices });
		const push = await load();
		await push.init();
		for (const permission of ['default', 'denied'] as const) {
			Object.defineProperty(Notification, 'permission', { configurable: true, value: permission });
			push.state.endpoint = 'https://push.example/stale';
			await push.loadForSettings();
			expect(browser.pushManager.getSubscription).not.toHaveBeenCalled();
			expect(push.current).toBe(permission === 'denied' ? 'blocked' : 'off');
			expect(push.state.endpoint).toBeNull();
			expect(push.state.devices).toEqual(devices);
		}
		expect(Notification.requestPermission).not.toHaveBeenCalled();
	});

	it('requests permission within the enabling gesture, before waiting for the server key', async () => {
		installBrowser();
		const key = Promise.withResolvers<{ public_key: string }>();
		mockPublicKey.mockReturnValue(key.promise);
		const push = await load();
		await push.init();
		const enabling = push.enable();
		expect(Notification.requestPermission).toHaveBeenCalledTimes(1);
		key.resolve({ public_key: 'BAAA' });
		await enabling;
		expect(push.current).toBe('on');
	});

	it('surfaces a key failure and lets the person retry without another permission request', async () => {
		installBrowser();
		mockPublicKey.mockRejectedValueOnce(new Error('offline')).mockResolvedValue({ public_key: 'BAAA' });
		const push = await load();
		await push.init();

		await expect(push.enable()).rejects.toThrow('offline');

		expect(push.state.busy).toBe(false);
		expect(mockSave).not.toHaveBeenCalled();
		Object.defineProperty(Notification, 'permission', { configurable: true, value: 'granted' });
		await push.enable();
		expect(push.current).toBe('on');
		expect(Notification.requestPermission).toHaveBeenCalledTimes(1);
	});

	it('offers enrollment again after reopening settings with a native subscription that failed to upload', async () => {
		const browser = installBrowser({ permission: 'granted' });
		mockPublicKey.mockResolvedValue({ public_key: 'BAAA' });
		mockSave.mockRejectedValueOnce(new Error('offline'));
		const push = await load();
		await push.init();
		await expect(push.enable()).rejects.toThrow('offline');
		await push.loadForSettings();
		expect(push.current).toBe('off');
		expect(mockGoal).not.toHaveBeenCalled();

		await push.enable();
		expect(push.current).toBe('on');
		expect(browser.pushManager.subscribe).toHaveBeenCalledTimes(1);
		expect(Notification.requestPermission).not.toHaveBeenCalled();
		expect(mockSave).toHaveBeenCalledTimes(2);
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
		const list = Promise.withResolvers<{ items: { endpoint: string }[] }>();
		mockList.mockReturnValueOnce(list.promise);
		const push = await load();
		await push.init();
		const loading = push.loadForSettings();
		expect(push.state.busy).toBe(true);
		list.resolve({ items: [{ endpoint: existing.endpoint }, { endpoint: 'https://push.example/other' }] });
		await loading;
		expect(push.state.busy).toBe(false);
		expect(push.current).toBe('on');

		mockRemove.mockImplementationOnce(async ({ throwOnError }) => {
			if (throwOnError) throw new Error('offline');
		});
		await expect(push.removeDevice(existing.endpoint)).rejects.toThrow('offline');
		expect(existing.unsubscribe).not.toHaveBeenCalled();
		expect(push.current).toBe('on');
		expect(push.state.busy).toBe(false);
		expect(push.state.devices.map((device) => device.endpoint)).toEqual([
			existing.endpoint,
			'https://push.example/other'
		]);
		const nativeRemoval = Promise.withResolvers<boolean>();
		existing.unsubscribe.mockReturnValueOnce(nativeRemoval.promise);
		const disabling = push.removeDevice(existing.endpoint);
		await vi.waitFor(() => expect(existing.unsubscribe).toHaveBeenCalled());
		expect(push.current).toBe('off');
		expect(push.state.devices.map((device) => device.endpoint)).toEqual(['https://push.example/other']);
		nativeRemoval.resolve(true);
		await disabling;

		expect(mockRemove).toHaveBeenCalledWith(
			expect.objectContaining({ body: { endpoint: 'https://push.example/here' } })
		);
		expect(existing.unsubscribe).toHaveBeenCalled();
		expect(push.current).toBe('off');
	});

	it('removes the registered endpoint when the browser has already dropped its subscription', async () => {
		const existing = fakeSubscription('https://push.example/here');
		const browser = installBrowser({ permission: 'granted', existing });
		mockList.mockResolvedValueOnce({ items: [{ endpoint: existing.endpoint }] });
		const push = await load();
		await push.init();
		await push.loadForSettings();
		browser.pushManager.getSubscription.mockResolvedValue(null);
		await push.removeDevice(existing.endpoint);
		expect(mockRemove).toHaveBeenCalledWith(expect.objectContaining({ body: { endpoint: existing.endpoint } }));
		expect(push.current).toBe('off');
	});

	it.each(['lookup', 'unsubscribe'])(
		'keeps a committed removal successful after a native %s failure',
		async (stage) => {
			const existing = fakeSubscription('https://push.example/here');
			const browser = installBrowser({ permission: 'granted', existing });
			mockList.mockResolvedValueOnce({ items: [{ endpoint: existing.endpoint }] });
			const push = await load();
			await push.init();
			await push.loadForSettings();
			expect(push.current).toBe('on');
			if (stage === 'lookup') browser.pushManager.getSubscription.mockRejectedValueOnce(new Error('unavailable'));
			else existing.unsubscribe.mockRejectedValueOnce(new Error('unavailable'));

			await expect(push.removeDevice(existing.endpoint)).resolves.toBeUndefined();
			expect(mockRemove).toHaveBeenCalledExactlyOnceWith({ body: { endpoint: existing.endpoint }, throwOnError: true });
			expect(push.current).toBe('off');
			expect(push.state.devices).toEqual([]);
			expect(push.state.busy).toBe(false);
		}
	);

	it('removes another device without touching this browser, and this device through the browser', async () => {
		const existing = fakeSubscription('https://push.example/here');
		installBrowser({ permission: 'granted', existing });
		mockList.mockResolvedValueOnce({ items: [{ endpoint: existing.endpoint }] });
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
