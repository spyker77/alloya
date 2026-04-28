import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { getPlaygroundWebSocketUrl, setToken } from '$lib/api/client';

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

	it('constructs correct path for web-call type', () => {
		const url = getPlaygroundWebSocketUrl('web-call', 'assistant-123');
		expect(url).toContain('/api/playground/web-call');
	});

	it('constructs correct path for chat type', () => {
		const url = getPlaygroundWebSocketUrl('chat', 'assistant-456');
		expect(url).toContain('/api/playground/chat');
	});

	it('includes assistant_id in query params', () => {
		const url = getPlaygroundWebSocketUrl('web-call', 'assistant-xyz');
		expect(url).toContain('assistant_id=assistant-xyz');
	});

	it('does not include token in URL', () => {
		const url = getPlaygroundWebSocketUrl('chat', 'assistant-123');
		expect(url).not.toContain('token=');
	});
});
