/// <reference types="@sveltejs/kit" />
/// <reference no-default-lib="true"/>
/// <reference lib="esnext" />
/// <reference lib="webworker" />
import { notificationOptions, openedFromPush, parsePushMessage, pickClient } from '$lib/push/sw-logic';

const sw = self as unknown as ServiceWorkerGlobalScope;

sw.addEventListener('install', () => {
	sw.skipWaiting();
});

sw.addEventListener('activate', (event) => {
	event.waitUntil(sw.clients.claim());
});

sw.addEventListener('push', (event) => {
	const message = parsePushMessage(event.data?.text());
	event.waitUntil(
		Promise.all([
			sw.registration.showNotification(message.title, notificationOptions(message)),
			'setAppBadge' in sw.navigator ? sw.navigator.setAppBadge().catch(() => undefined) : Promise.resolve()
		])
	);
});

sw.addEventListener('notificationclick', (event) => {
	event.notification.close();
	const target = openedFromPush((event.notification.data as { url?: string } | undefined)?.url ?? '/dashboard');
	event.waitUntil(
		sw.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(async (clients) => {
			const existing = pickClient(clients, sw.location.origin);
			if (existing) {
				await existing.focus();
				await existing.navigate(target);
				return;
			}
			await sw.clients.openWindow(target);
		})
	);
});

sw.addEventListener('pushsubscriptionchange', (event) => {
	event.waitUntil(
		sw.clients
			.matchAll({ type: 'window' })
			.then((clients) => clients.forEach((client) => client.postMessage({ type: 'push-subscription-changed' })))
	);
});
