import { describe, expect, it } from 'vitest';
import { notificationOptions, openedFromPush, parsePushMessage, pickClient } from '#lib/push/sw-logic.js';

describe('parsePushMessage', () => {
	it('keeps the policy-shaped fields and nothing else', () => {
		const message = parsePushMessage(
			JSON.stringify({
				event: 'new_call',
				call_id: 'abc',
				title: 'Новый звонок',
				body: 'Ассистент решил вопрос',
				url: '/dashboard/calls/abc',
				tag: 'new_call:abc',
				phone: '+79161234567'
			})
		);
		expect(message).toEqual({
			event: 'new_call',
			call_id: 'abc',
			title: 'Новый звонок',
			body: 'Ассистент решил вопрос',
			url: '/dashboard/calls/abc',
			tag: 'new_call:abc'
		});
	});

	it('falls back to a safe generic notification on garbage or a foreign url', () => {
		expect(parsePushMessage('not json').url).toBe('/dashboard');
		expect(parsePushMessage(null).title).toBe('аллоя');
		expect(parsePushMessage(JSON.stringify({ url: 'https://evil.example/x' })).url).toBe('/dashboard');
	});
});

describe('notificationOptions and click routing', () => {
	it('tags by event and call so a repeated push replaces the earlier one', () => {
		const options = notificationOptions(
			parsePushMessage(
				JSON.stringify({ event: 'new_call', call_id: 'abc', url: '/dashboard/calls/abc', tag: 'new_call:abc' })
			)
		);
		expect(options.tag).toBe('new_call:abc');
		expect(options.data.url).toBe('/dashboard/calls/abc');
		expect(options.lang).toBe('ru');
	});

	it('marks the opened page as coming from a push without touching the path', () => {
		expect(openedFromPush('/dashboard/calls/abc')).toBe('/dashboard/calls/abc?source=push');
		expect(openedFromPush('/dashboard/settings?tab=billing')).toBe('/dashboard/settings?tab=billing&source=push');
	});

	it('prefers an already open window of ours', () => {
		const ours = { url: 'https://alloya.ru/dashboard' };
		expect(pickClient([{ url: 'https://other.example/' }, ours], 'https://alloya.ru')).toBe(ours);
		expect(pickClient([], 'https://alloya.ru')).toBeNull();
	});
});
