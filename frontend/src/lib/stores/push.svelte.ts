import { browser } from '$app/env';
import {
	listPushSubscriptions,
	pushPublicKey,
	removePushSubscription,
	savePushSubscription,
	type PushSubscriptionResponse
} from '#lib/api/generated/index.js';
import {
	applicationServerKey,
	platformFor,
	pushStateFor,
	readEnvironment,
	type PushPlatform,
	type PushState
} from '#lib/push/platform.js';
import { MetrikaGoal, reachGoal } from '#lib/utils/metrika.js';

type InstallPromptEvent = Event & {
	prompt: () => Promise<void>;
	userChoice: Promise<{ outcome: 'accepted' | 'dismissed' }>;
};

const state = $state({
	platform: 'unsupported' as PushPlatform,
	permission: null as NotificationPermission | null,
	endpoint: null as string | null,
	devices: [] as PushSubscriptionResponse[],
	installPrompt: null as InstallPromptEvent | null,
	busy: false
});

async function registration(): Promise<ServiceWorkerRegistration | null> {
	if (!browser || !('serviceWorker' in navigator)) return null;
	return navigator.serviceWorker.ready;
}

async function currentSubscription(): Promise<PushSubscription | null> {
	readPermission();
	if (state.permission !== 'granted') return null;
	const reg = await registration();
	return reg ? reg.pushManager.getSubscription() : null;
}

async function upload(subscription: PushSubscription): Promise<void> {
	const json = subscription.toJSON();
	await savePushSubscription({
		body: {
			endpoint: json.endpoint ?? subscription.endpoint,
			keys: { p256dh: json.keys?.p256dh ?? '', auth: json.keys?.auth ?? '' },
			expiration_time: subscription.expirationTime ?? null
		},
		throwOnError: true
	});
}

async function refreshDevices(): Promise<PushSubscriptionResponse[] | null> {
	try {
		const result = await listPushSubscriptions({ throwOnError: true });
		state.devices = result.items;
		return result.items;
	} catch {
		state.devices = [];
		return null;
	}
}

let listenersBound = false;

function readPermission(): void {
	state.permission = 'Notification' in window ? Notification.permission : null;
}

async function init(): Promise<void> {
	if (!browser) return;
	readPermission();
	if (listenersBound) return;
	listenersBound = true;
	state.platform = platformFor(readEnvironment(window));
	window.addEventListener('beforeinstallprompt', (event) => {
		event.preventDefault();
		state.installPrompt = event as InstallPromptEvent;
	});
	window.addEventListener('appinstalled', () => {
		state.installPrompt = null;
		reachGoal(MetrikaGoal.AppInstalled);
	});
	navigator.serviceWorker?.addEventListener('message', (event) => {
		if (event.data?.type === 'push-subscription-changed') void resync();
	});
	document.addEventListener('visibilitychange', () => {
		if (document.visibilityState !== 'visible') return;
		readPermission();
		void navigator.clearAppBadge?.();
	});
	void navigator.clearAppBadge?.();
}

async function resync(): Promise<void> {
	if (state.platform !== 'ready' || state.permission !== 'granted') return;
	const existing = await currentSubscription();
	if (existing) await upload(existing);
	state.endpoint = existing?.endpoint ?? null;
}

async function loadForSettings(): Promise<void> {
	if (state.platform !== 'ready' || state.busy) return;
	state.busy = true;
	try {
		const endpoint = (await currentSubscription())?.endpoint ?? null;
		const devices = await refreshDevices();
		const enrolled = devices ? devices.some((device) => device.endpoint === endpoint) : state.endpoint === endpoint;
		state.endpoint = enrolled ? endpoint : null;
	} catch {
		state.devices = [];
	} finally {
		state.busy = false;
	}
}

async function enable(): Promise<PushState> {
	state.busy = true;
	try {
		readPermission();
		if (state.permission === 'default') state.permission = await Notification.requestPermission();
		if (state.permission !== 'granted') return current();
		const { public_key: publicKey } = await pushPublicKey({ throwOnError: true });
		const reg = await registration();
		if (!reg) return current();

		const subscription =
			(await reg.pushManager.getSubscription()) ??
			(await reg.pushManager.subscribe({
				userVisibleOnly: true,
				applicationServerKey: applicationServerKey(publicKey)
			}));
		await upload(subscription);
		state.endpoint = subscription.endpoint;
		await refreshDevices();
		reachGoal(MetrikaGoal.PushEnabled);
		return current();
	} finally {
		state.busy = false;
	}
}

async function removeDevice(endpoint: string): Promise<void> {
	state.busy = true;
	try {
		await removePushSubscription({ body: { endpoint }, throwOnError: true });
		state.devices = state.devices.filter((device) => device.endpoint !== endpoint);
		if (state.endpoint === endpoint) {
			state.endpoint = null;
			try {
				const subscription = await currentSubscription();
				if (subscription?.endpoint === endpoint) await subscription.unsubscribe();
			} catch {
				console.warn('Could not clean up the local push subscription');
			}
		}
	} finally {
		state.busy = false;
	}
}

async function install(): Promise<void> {
	const prompt = state.installPrompt;
	if (!prompt) return;
	await prompt.prompt();
	await prompt.userChoice;
	state.installPrompt = null;
}

function current(): PushState {
	return pushStateFor(state.platform, state.permission, state.endpoint !== null);
}

export const push = {
	get state() {
		return state;
	},
	get current() {
		return current();
	},
	init,
	loadForSettings,
	enable,
	removeDevice,
	install,
	resync
};
