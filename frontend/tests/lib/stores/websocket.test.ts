import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Mock } from 'vitest';

const { mockGetToken, mockTryRefresh } = vi.hoisted(() => ({
	mockGetToken: vi.fn(),
	mockTryRefresh: vi.fn()
}));

vi.mock('#lib/api/client.js', () => ({
	getLiveWebSocketUrl: () => 'ws://test/api/live/ws',
	getToken: mockGetToken,
	tryRefresh: mockTryRefresh
}));

vi.mock('#lib/i18n/messages-shared.js', () => ({
	errors_networkconnect: () => 'network-connect',
	errors_networkreconnect: () => 'network-reconnect',
	errors_connectionerror: () => 'connection-error',
	auth_sessionexpired: () => 'session-expired'
}));

interface FakeSock {
	url: string;
	protocols: string[];
	readyState: number;
	onopen: (() => void) | null;
	onmessage: ((ev: { data: string }) => void) | null;
	onerror: (() => void) | null;
	onclose: ((ev: { code: number; reason?: string }) => void) | null;
	send: Mock;
	close: Mock;
}

let sockets: FakeSock[] = [];
let constructorThrows = false;

class FakeWS {
	static OPEN = 1;
	url: string;
	protocols: string[];
	readyState = 1;
	onopen: FakeSock['onopen'] = null;
	onmessage: FakeSock['onmessage'] = null;
	onerror: FakeSock['onerror'] = null;
	onclose: FakeSock['onclose'] = null;
	send = vi.fn();
	close = vi.fn();

	constructor(url: string, protocols: string[] = []) {
		if (constructorThrows) throw new Error('boom');
		this.url = url;
		this.protocols = protocols;
		sockets.push(this as unknown as FakeSock);
	}
}

beforeEach(async () => {
	sockets = [];
	constructorThrows = false;
	mockGetToken.mockReturnValue('tok-123');
	mockTryRefresh.mockResolvedValue(false);

	vi.resetModules();
	vi.useFakeTimers();
	vi.stubGlobal('WebSocket', FakeWS);
});

afterEach(() => {
	vi.useRealTimers();
	vi.unstubAllGlobals();
});

async function loadStore() {
	const mod = await import('#lib/stores/websocket.svelte.js');
	return mod.liveWebSocket;
}

beforeAll(async () => {
	await import('#lib/stores/websocket.svelte.js');
});

describe('WebSocketStore', () => {
	it('starts disconnected with no error', async () => {
		const ws = await loadStore();
		expect(ws.status).toBe('disconnected');
		expect(ws.error).toBe(null);
		expect(ws.isConnected).toBe(false);
	});

	it('errors out cleanly when no auth token is available', async () => {
		mockGetToken.mockReturnValue(null);
		const ws = await loadStore();
		ws.connect();

		expect(ws.status).toBe('error');
		expect(ws.error).toBe('session-expired');
		expect(sockets).toHaveLength(0);
	});

	it('opens a socket with bearer subprotocol and goes connected on open', async () => {
		const ws = await loadStore();
		ws.connect();

		expect(sockets[0].protocols).toEqual(['access_token.tok-123', 'alloya.v1']);
		sockets[0].onopen?.();

		expect(ws.status).toBe('connected');
		expect(ws.isConnected).toBe(true);
		expect(ws.error).toBe(null);
	});

	it('captures connection-construction errors', async () => {
		const ws = await loadStore();
		constructorThrows = true;
		ws.connect();

		expect(ws.status).toBe('error');
		expect(ws.error).toBe('network-connect');
	});

	it('dispatches messages to subscribed handlers by event type', async () => {
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();

		const handler = vi.fn();
		ws.on('phone_status_changed', handler);

		const evt = { type: 'phone_status_changed', phone_id: 'p-1', status: 'active', timestamp: 't' };
		sockets[0].onmessage?.({ data: JSON.stringify(evt) });

		expect(handler).toHaveBeenCalledWith(evt);
	});

	it('returns an unsubscribe function from on()', async () => {
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();

		const handler = vi.fn();
		const off = ws.on('pong', handler);
		off();

		sockets[0].onmessage?.({ data: JSON.stringify({ type: 'pong', timestamp: 't' }) });
		expect(handler).not.toHaveBeenCalled();
	});

	it('logs and ignores malformed messages', async () => {
		const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();

		sockets[0].onmessage?.({ data: 'not-json' });

		expect(errSpy).toHaveBeenCalled();
		expect(ws.status).toBe('connected');
	});

	it('a frame that is not the ready frame does not establish the session', async () => {
		const ws = await loadStore();
		const handler = vi.fn();
		ws.on('reconnected', handler);

		ws.connect();
		sockets[0].onopen?.();
		sockets[0].onmessage?.({ data: JSON.stringify({ type: 'active_calls', calls: [] }) });

		sockets[0].onclose?.({ code: 1011 });
		await vi.advanceTimersByTimeAsync(1000);
		sockets[1].onopen?.();
		sockets[1].onmessage?.({ data: JSON.stringify({ type: 'error', message: 'nope' }) });
		await vi.advanceTimersByTimeAsync(0);

		expect(handler).not.toHaveBeenCalled();

		sockets[1].onmessage?.({ data: JSON.stringify({ type: 'active_calls', calls: [] }) });
		await vi.advanceTimersByTimeAsync(0);

		expect(handler).toHaveBeenCalledOnce();
	});

	it('emits a "reconnected" event on second-and-later opens', async () => {
		const ws = await loadStore();
		const handler = vi.fn();
		ws.on('reconnected', handler);

		ws.connect();
		sockets[0].onopen?.();
		sockets[0].onmessage?.({ data: JSON.stringify({ type: 'active_calls', calls: [] }) });
		expect(handler).not.toHaveBeenCalled();

		// Trigger a non-clean close → backoff schedules a reconnect.
		sockets[0].onclose?.({ code: 1011 });
		await vi.advanceTimersByTimeAsync(1000);
		sockets[1].onopen?.();
		sockets[1].onmessage?.({ data: JSON.stringify({ type: 'active_calls', calls: [] }) });
		await vi.advanceTimersByTimeAsync(0);

		expect(handler).toHaveBeenCalledOnce();
	});

	it('schedules reconnect with exponential backoff on abnormal close', async () => {
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();

		sockets[0].onclose?.({ code: 1011 });
		expect(ws.status).toBe('disconnected');

		await vi.advanceTimersByTimeAsync(1000);
		expect(sockets).toHaveLength(2);
	});

	it('does not auto-reconnect on a normal (1000) close', async () => {
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();

		sockets[0].onclose?.({ code: 1000 });
		await vi.advanceTimersByTimeAsync(60_000);

		expect(sockets).toHaveLength(1);
	});

	it('on auth-expired close (4001) tries refresh and reconnects on success', async () => {
		mockTryRefresh.mockResolvedValue(true);
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();

		sockets[0].onclose?.({ code: 4001 });
		await vi.runAllTimersAsync();

		expect(mockTryRefresh).toHaveBeenCalled();
		expect(sockets.length).toBeGreaterThan(1);
	});

	it('on 4001 goes terminal only once the refresh token itself is gone', async () => {
		mockTryRefresh.mockImplementation(async () => {
			mockGetToken.mockReturnValue(null);
			return false;
		});
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();

		sockets[0].onclose?.({ code: 4001 });
		await vi.runAllTimersAsync();

		expect(ws.status).toBe('error');
		expect(ws.error).toBe('session-expired');
	});

	it('on 4001 with a transient refresh failure retries instead of going terminal', async () => {
		mockTryRefresh.mockResolvedValue(false);
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();

		sockets[0].onclose?.({ code: 4001 });
		await vi.advanceTimersByTimeAsync(5000);

		expect(ws.status).not.toBe('error');
		expect(sockets.length).toBeGreaterThan(1);
	});

	it('on 4001 when refresh rejects retries instead of going terminal', async () => {
		mockTryRefresh.mockRejectedValue(new Error('net'));
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();

		sockets[0].onclose?.({ code: 4001 });
		await vi.advanceTimersByTimeAsync(5000);

		expect(ws.status).not.toBe('error');
		expect(sockets.length).toBeGreaterThan(1);
	});

	it('refreshes at most once across consecutive 4001 closes', async () => {
		mockTryRefresh.mockResolvedValue(true);
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();

		sockets[0].onclose?.({ code: 4001 });
		await vi.runAllTimersAsync();
		sockets[sockets.length - 1].onclose?.({ code: 4001 });
		await vi.runAllTimersAsync();

		expect(mockTryRefresh).toHaveBeenCalledOnce();
		expect(ws.status).toBe('error');
	});

	it('does not burn a refresh on a 1006 network close', async () => {
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();

		sockets[0].onclose?.({ code: 1006 });
		await vi.advanceTimersByTimeAsync(5000);

		expect(mockTryRefresh).not.toHaveBeenCalled();
		expect(sockets.length).toBeGreaterThan(1);
	});

	it('surfaces a network-reconnect error past MAX_RECONNECT_ATTEMPTS but never stops retrying', async () => {
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();

		for (let i = 0; i < 6; i++) {
			const last = sockets[sockets.length - 1];
			last.onclose?.({ code: 1011 });
			await vi.runAllTimersAsync();
		}

		expect(ws.error).toBe('network-reconnect');

		const attemptsSoFar = sockets.length;
		sockets[sockets.length - 1].onclose?.({ code: 1011 });
		await vi.runAllTimersAsync();

		expect(sockets.length).toBeGreaterThan(attemptsSoFar);
	});

	it('onerror sets error status', async () => {
		const ws = await loadStore();
		ws.connect();
		sockets[0].onerror?.();

		expect(ws.status).toBe('error');
		expect(ws.error).toBe('connection-error');
	});

	it('disconnect on an open socket detaches handlers and closes with 1000', async () => {
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();
		const sock = sockets[0];

		ws.disconnect();

		expect(sock.close).toHaveBeenCalledWith(1000, 'User disconnected');
		expect(sock.onopen).toBeNull();
		expect(sock.onmessage).toBeNull();
		expect(sock.onerror).toBeNull();
		expect(sock.onclose).toBeNull();
		expect(ws.status).toBe('disconnected');
	});

	it('disconnect cancels a pending reconnect timer', async () => {
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();

		sockets[0].onclose?.({ code: 1011 }); // schedules a reconnect
		ws.disconnect();
		await vi.advanceTimersByTimeAsync(60_000);

		expect(sockets).toHaveLength(1); // reconnect never fired
	});

	it('send returns true when open and forwards JSON', async () => {
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();

		const ok = ws.send({ hello: 'world' });
		expect(ok).toBe(true);
		expect(sockets[0].send).toHaveBeenCalledWith(JSON.stringify({ hello: 'world' }));
	});

	it('send returns false when not open', async () => {
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();
		sockets[0].readyState = 3; // CLOSED

		expect(ws.send({ x: 1 })).toBe(false);
	});

	it('send returns false before any connect', async () => {
		const ws = await loadStore();
		expect(ws.send({ x: 1 })).toBe(false);
	});

	it('heartbeats with ping frames at the configured interval', async () => {
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();
		sockets[0].send.mockClear();

		await vi.advanceTimersByTimeAsync(15_000);
		expect(sockets[0].send).toHaveBeenCalledTimes(1);
		const payload = JSON.parse(sockets[0].send.mock.calls[0][0] as string);
		expect(payload.type).toBe('ping');
		sockets[0].onmessage?.({ data: JSON.stringify({ type: 'pong', timestamp: '2026-09-25T10:00:00Z' }) });

		await vi.advanceTimersByTimeAsync(15_000);
		expect(sockets[0].send).toHaveBeenCalledTimes(2);
	});

	it('stops heartbeating after disconnect', async () => {
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();

		ws.disconnect();
		sockets[0].send.mockClear();
		await vi.advanceTimersByTimeAsync(60_000);

		expect(sockets[0].send).not.toHaveBeenCalled();
	});

	it('drops a socket that stopped answering its heartbeats and reconnects', async () => {
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();

		await vi.advanceTimersByTimeAsync(30_000);
		expect(sockets[0].close).toHaveBeenCalled();
		expect(ws.status).toBe('disconnected');

		await vi.advanceTimersByTimeAsync(1_000);
		expect(sockets).toHaveLength(2);
	});

	it('keeps a background socket whose throttled heartbeat fires late but is always answered', async () => {
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();

		for (let beat = 0; beat < 4; beat++) {
			await vi.advanceTimersByTimeAsync(15_000);
			sockets[0].onmessage?.({ data: JSON.stringify({ type: 'pong', timestamp: '2026-09-25T10:00:00Z' }) });
			vi.setSystemTime(Date.now() + 60_000);
		}

		expect(sockets).toHaveLength(1);
		expect(sockets[0].close).not.toHaveBeenCalled();
	});

	it('keeps a socket that keeps answering its heartbeats', async () => {
		const ws = await loadStore();
		ws.connect();
		sockets[0].onopen?.();

		for (let beat = 0; beat < 8; beat++) {
			await vi.advanceTimersByTimeAsync(15_000);
			sockets[0].onmessage?.({ data: JSON.stringify({ type: 'pong', timestamp: '2026-09-25T10:00:00Z' }) });
		}

		expect(sockets).toHaveLength(1);
		expect(sockets[0].close).not.toHaveBeenCalled();
		expect(ws.status).toBe('connected');
	});

	it('connect short-circuits if already connecting', async () => {
		const ws = await loadStore();
		ws.connect();
		ws.connect();

		expect(sockets).toHaveLength(1);
	});
});
