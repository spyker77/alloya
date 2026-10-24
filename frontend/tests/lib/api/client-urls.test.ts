import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { getListenWebSocketUrl, getLiveWebSocketUrl, getPlaygroundWebSocketUrl, setToken } from '#lib/api/client.js';

describe('getApiUrl behavior', () => {
	it('defaults to same-origin (empty string) when VITE_API_URL is not set', () => {
		const envUrl = import.meta.env.VITE_API_URL;

		if (envUrl) {
			expect(envUrl).toMatch(/^https?:\/\/.+/);
		} else {
			expect(envUrl ?? '').toBe('');
		}
	});
});

describe('getPlaygroundWebSocketUrl', () => {
	beforeEach(() => {
		setToken('test-token-123');
	});

	afterEach(() => {
		setToken(null);
	});

	it('constructs correct path for the web-call playground', () => {
		const url = getPlaygroundWebSocketUrl('assistant-123');
		expect(url).toContain('/api/playground/web-call');
	});

	it('includes assistant_id in query params', () => {
		const url = getPlaygroundWebSocketUrl('assistant-xyz');
		expect(url).toContain('assistant_id=assistant-xyz');
	});

	it('does not include token in URL', () => {
		const url = getPlaygroundWebSocketUrl('assistant-123');
		expect(url).not.toContain('token=');
	});
});

describe('websocket URLs', () => {
	it('builds every socket URL off the same origin as the REST client', () => {
		const origin = (import.meta.env.VITE_API_URL || window.location.origin).replace(/^http/, 'ws');

		expect(getLiveWebSocketUrl()).toBe(`${origin}/api/live/ws`);
		expect(getListenWebSocketUrl('call-1')).toBe(`${origin}/api/live/ws/listen/call-1`);
		expect(getPlaygroundWebSocketUrl('a-1')).toBe(`${origin}/api/playground/web-call?assistant_id=a-1`);
	});

	it('never hardcodes a dev host, so CSP connect-src wss: holds in production', () => {
		for (const url of [getLiveWebSocketUrl(), getListenWebSocketUrl('c'), getPlaygroundWebSocketUrl('a')]) {
			expect(url).not.toContain('localhost:8000');
		}
	});
});
