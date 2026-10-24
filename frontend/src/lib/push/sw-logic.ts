import * as m from '#lib/i18n/messages-shared.js';

export type PushMessage = {
	event: string;
	call_id: string | null;
	title: string;
	body: string;
	url: string;
	tag: string;
};

const DEFAULT_MESSAGE: PushMessage = {
	event: 'unknown',
	call_id: null,
	title: m.push_fallback_title(),
	body: m.push_fallback_body(),
	url: '/dashboard',
	tag: 'alloya'
};

export function parsePushMessage(raw: string | null | undefined): PushMessage {
	if (!raw) return DEFAULT_MESSAGE;
	try {
		const parsed = JSON.parse(raw) as Partial<PushMessage>;
		const url = typeof parsed.url === 'string' && parsed.url.startsWith('/') ? parsed.url : DEFAULT_MESSAGE.url;
		return {
			event: typeof parsed.event === 'string' ? parsed.event : DEFAULT_MESSAGE.event,
			call_id: typeof parsed.call_id === 'string' ? parsed.call_id : null,
			title: typeof parsed.title === 'string' && parsed.title ? parsed.title : DEFAULT_MESSAGE.title,
			body: typeof parsed.body === 'string' ? parsed.body : DEFAULT_MESSAGE.body,
			url,
			tag: typeof parsed.tag === 'string' && parsed.tag ? parsed.tag : DEFAULT_MESSAGE.tag
		};
	} catch {
		return DEFAULT_MESSAGE;
	}
}

export function notificationOptions(message: PushMessage): NotificationOptions & { data: { url: string } } {
	return {
		body: message.body,
		icon: '/icon-192.png',
		badge: '/icon-192-maskable.png',
		tag: message.tag,
		lang: 'ru',
		data: { url: message.url }
	};
}

export function openedFromPush(url: string): string {
	const target = new URL(url, 'https://alloya.local');
	target.searchParams.set('source', 'push');
	return `${target.pathname}${target.search}`;
}

export function pickClient<T extends { url: string }>(clients: readonly T[], origin: string): T | null {
	return clients.find((client) => client.url.startsWith(origin)) ?? null;
}
