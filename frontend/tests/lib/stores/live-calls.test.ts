import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Mock } from 'vitest';

const { mockGetToken, mockTryRefresh, mockGetLiveCalls } = vi.hoisted(() => ({
	mockGetToken: vi.fn(),
	mockTryRefresh: vi.fn(),
	mockGetLiveCalls: vi.fn()
}));

vi.mock('$lib/api/client', () => ({
	getLiveWebSocketUrl: () => 'ws://test/api/live/ws',
	getToken: mockGetToken,
	tryRefresh: mockTryRefresh
}));

vi.mock('$lib/api/generated', async (importOriginal) => ({
	...(await importOriginal<typeof import('$lib/api/generated')>()),
	getLiveCalls: mockGetLiveCalls
}));

vi.mock('$lib/i18n/messages-shared', () => ({
	common_unknown: () => 'unknown',
	errors_networkconnect: () => 'network-connect',
	errors_networkreconnect: () => 'network-reconnect',
	errors_connectionerror: () => 'connection-error',
	auth_sessionexpired: () => 'session-expired'
}));

interface FakeSock {
	readyState: number;
	onopen: (() => void) | null;
	onmessage: ((ev: { data: string }) => void) | null;
	onerror: (() => void) | null;
	onclose: ((ev: { code: number }) => void) | null;
	send: Mock;
	close: Mock;
}

let sockets: FakeSock[] = [];

class FakeWS {
	static OPEN = 1;
	readyState = 1;
	onopen: FakeSock['onopen'] = null;
	onmessage: FakeSock['onmessage'] = null;
	onerror: FakeSock['onerror'] = null;
	onclose: FakeSock['onclose'] = null;
	send = vi.fn();
	close = vi.fn();

	constructor() {
		sockets.push(this as unknown as FakeSock);
	}
}

const COMPLETED_CALL_REMOVAL_DELAY_MS = 60000;

function liveCallFrame(id: string, startedAt: string, overrides: Record<string, unknown> = {}) {
	return {
		call_id: id,
		called_number: `+7999${id}`,
		direction: 'outgoing',
		status: 'processing',
		started_at: startedAt,
		messages: [],
		...overrides
	};
}

async function loadStores() {
	const { liveWebSocket } = await import('$lib/stores/websocket.svelte');
	const { liveCalls } = await import('$lib/stores/live-calls.svelte');
	return { liveWebSocket, liveCalls };
}

async function connectedStores() {
	const { liveWebSocket, liveCalls } = await loadStores();
	liveWebSocket.connect();
	liveCalls.start();
	await vi.advanceTimersByTimeAsync(0);
	sockets[0].onopen?.();
	return { liveWebSocket, liveCalls };
}

function deliver(socket: FakeSock, event: unknown) {
	socket.onmessage?.({ data: JSON.stringify(event) });
}

beforeEach(() => {
	sockets = [];
	mockGetToken.mockReturnValue('tok-123');
	mockTryRefresh.mockResolvedValue(false);
	mockGetLiveCalls.mockResolvedValue([]);

	vi.resetModules();
	vi.useFakeTimers();
	vi.stubGlobal('WebSocket', FakeWS);
});

afterEach(() => {
	vi.useRealTimers();
	vi.unstubAllGlobals();
});

describe('LiveCallsStore', () => {
	it('starts empty', async () => {
		const { liveCalls } = await loadStores();

		expect(liveCalls.sorted).toEqual([]);
		expect(liveCalls.activeCount).toBe(0);
	});

	it('seeds itself from the REST snapshot when it starts', async () => {
		mockGetLiveCalls.mockResolvedValue([liveCallFrame('a', '2026-08-14T10:00:00Z')]);
		const { liveCalls } = await loadStores();

		liveCalls.start();
		await vi.advanceTimersByTimeAsync(0);

		expect(liveCalls.sorted.map((c) => c.id)).toEqual(['a']);
		expect(liveCalls.activeCount).toBe(1);
	});

	it('is idempotent so a re-running auth effect cannot orphan a set of handlers', async () => {
		const { liveCalls } = await connectedStores();

		liveCalls.start();
		liveCalls.start();
		await vi.advanceTimersByTimeAsync(0);
		expect(mockGetLiveCalls).toHaveBeenCalledTimes(1);

		liveCalls.stop();
		deliver(sockets[0], {
			type: 'call_started',
			call_id: 'a',
			data: { called_number: '+79990000001', direction: 'outgoing', started_at: '2026-08-14T10:00:00Z' },
			timestamp: '2026-08-14T10:00:00Z'
		});

		expect(liveCalls.sorted).toEqual([]);
	});

	it('sorts newest first regardless of arrival order', async () => {
		const { liveCalls } = await connectedStores();

		deliver(sockets[0], {
			type: 'active_calls',
			calls: [liveCallFrame('older', '2026-08-14T10:00:00Z'), liveCallFrame('newer', '2026-08-14T10:05:00Z')],
			timestamp: '2026-08-14T10:05:01Z'
		});

		expect(liveCalls.sorted.map((c) => c.id)).toEqual(['newer', 'older']);
	});

	it('adds a call on call_started and appends its transcript', async () => {
		const { liveCalls } = await connectedStores();

		deliver(sockets[0], {
			type: 'call_started',
			call_id: 'a',
			data: { called_number: '+79990000001', direction: 'incoming', started_at: '2026-08-14T10:00:00Z' },
			timestamp: '2026-08-14T10:00:00Z'
		});
		deliver(sockets[0], {
			type: 'transcript_update',
			call_id: 'a',
			message: { speaker: 'caller', kind: 'speech', message: 'здравствуйте' },
			timestamp: '2026-08-14T10:00:01Z'
		});
		deliver(sockets[0], {
			type: 'transcript_update',
			call_id: 'a',
			message: { speaker: 'assistant', kind: 'speech', message: 'слушаю вас' },
			timestamp: '2026-08-14T10:00:02Z'
		});

		expect(liveCalls.get('a')?.calledNumber).toBe('+79990000001');
		expect(liveCalls.get('a')?.messages.map((msg) => msg.content)).toEqual(['здравствуйте', 'слушаю вас']);
	});

	it('amends a captured row after reconnect without replacing a newer assistant reply', async () => {
		const { liveCalls } = await connectedStores();
		deliver(sockets[0], {
			type: 'active_calls',
			calls: [
				{
					...liveCallFrame('a', '2026-08-14T10:00:00Z'),
					messages: [
						{ speaker: 'assistant', kind: 'speech', message: 'Первый ответ', sequence: 4 },
						{ speaker: 'assistant', kind: 'speech', message: 'Второй ответ', sequence: 6 }
					]
				}
			],
			timestamp: '2026-08-14T10:00:01Z'
		});
		const correction = {
			type: 'transcript_update',
			call_id: 'a',
			timestamp: '2026-08-14T10:00:02Z',
			message: { speaker: 'assistant', kind: 'speech', message: 'Первый ответ…', sequence: 4, replaces_open_turn: true }
		};
		deliver(sockets[0], correction);
		deliver(sockets[0], correction);
		expect(liveCalls.get('a')?.messages.map((msg) => [msg.sequence, msg.content])).toEqual([
			[4, 'Первый ответ…'],
			[6, 'Второй ответ']
		]);
	});

	it('collapses a growing prefix into one turn instead of appending duplicates', async () => {
		const { liveCalls } = await connectedStores();

		deliver(sockets[0], {
			type: 'call_started',
			call_id: 'a',
			data: { called_number: '+79990000001', direction: 'outgoing', started_at: '2026-08-14T10:00:00Z' },
			timestamp: '2026-08-14T10:00:00Z'
		});
		for (const [i, text] of ['я хочу', 'я хочу записаться', 'я хочу записаться на завтра'].entries()) {
			deliver(sockets[0], {
				type: 'transcript_update',
				call_id: 'a',
				message: { speaker: 'caller', kind: 'speech', message: text, replaces_open_turn: i > 0 },
				timestamp: '2026-08-14T10:00:01Z'
			});
		}

		expect(liveCalls.get('a')?.messages.map((msg) => msg.content)).toEqual(['я хочу записаться на завтра']);
	});

	it('appends a revision the backend did NOT flag, instead of guessing it is a prefix', async () => {
		const { liveCalls } = await connectedStores();

		deliver(sockets[0], {
			type: 'call_started',
			call_id: 'a',
			data: { called_number: '+79990000001', direction: 'outgoing', started_at: '2026-08-14T10:00:00Z' },
			timestamp: '2026-08-14T10:00:00Z'
		});
		for (const text of ['я хочу', 'я хочу записаться']) {
			deliver(sockets[0], {
				type: 'transcript_update',
				call_id: 'a',
				message: { speaker: 'caller', kind: 'speech', message: text },
				timestamp: '2026-08-14T10:00:01Z'
			});
		}

		expect(liveCalls.get('a')?.messages.map((msg) => msg.content)).toEqual(['я хочу', 'я хочу записаться']);
	});

	it('rewrites an open turn in place when the backend replaces it', async () => {
		const { liveCalls } = await connectedStores();

		deliver(sockets[0], {
			type: 'call_started',
			call_id: 'a',
			data: { called_number: '+79990000001', direction: 'outgoing', started_at: '2026-08-14T10:00:00Z' },
			timestamp: '2026-08-14T10:00:00Z'
		});
		deliver(sockets[0], {
			type: 'transcript_update',
			call_id: 'a',
			message: { speaker: 'caller', kind: 'speech', message: 'зпись' },
			timestamp: '2026-08-14T10:00:01Z'
		});
		deliver(sockets[0], {
			type: 'transcript_update',
			call_id: 'a',
			message: { speaker: 'assistant', kind: 'speech', message: 'секунду' },
			timestamp: '2026-08-14T10:00:02Z'
		});
		deliver(sockets[0], {
			type: 'transcript_update',
			call_id: 'a',
			message: { speaker: 'caller', kind: 'speech', message: 'запись', replaces_open_turn: true },
			timestamp: '2026-08-14T10:00:03Z'
		});

		expect(liveCalls.get('a')?.messages.map((msg) => msg.content)).toEqual(['запись', 'секунду']);
	});

	it('ignores transcript for a call it never saw start', async () => {
		const { liveCalls } = await connectedStores();

		deliver(sockets[0], {
			type: 'transcript_update',
			call_id: 'ghost',
			message: { speaker: 'caller', kind: 'speech', message: 'привет' },
			timestamp: '2026-08-14T10:00:01Z'
		});

		expect(liveCalls.has('ghost')).toBe(false);
	});

	it('keeps an ended call visible for the grace window, then drops it', async () => {
		const { liveCalls } = await connectedStores();

		deliver(sockets[0], {
			type: 'call_started',
			call_id: 'a',
			data: { called_number: '+79990000001', direction: 'outgoing', started_at: '2026-08-14T10:00:00Z' },
			timestamp: '2026-08-14T10:00:00Z'
		});
		deliver(sockets[0], {
			type: 'call_ended',
			call_id: 'a',
			data: { duration: 42, status: 'completed', billed_cost: 1200, currency: 'RUB' },
			timestamp: '2026-08-14T10:00:42Z'
		});

		expect(liveCalls.get('a')?.status).toBe('completed');
		expect(liveCalls.get('a')?.duration).toBe(42);
		expect(liveCalls.activeCount).toBe(0);

		await vi.advanceTimersByTimeAsync(COMPLETED_CALL_REMOVAL_DELAY_MS);

		expect(liveCalls.has('a')).toBe(false);
	});

	it('does not let active_calls resurrect a call it already tracks', async () => {
		const { liveCalls } = await connectedStores();

		deliver(sockets[0], {
			type: 'call_started',
			call_id: 'a',
			data: { called_number: '+79990000001', direction: 'outgoing', started_at: '2026-08-14T10:00:00Z' },
			timestamp: '2026-08-14T10:00:00Z'
		});
		deliver(sockets[0], {
			type: 'call_ended',
			call_id: 'a',
			data: { duration: 42, status: 'completed' },
			timestamp: '2026-08-14T10:00:42Z'
		});
		deliver(sockets[0], {
			type: 'active_calls',
			calls: [liveCallFrame('a', '2026-08-14T10:00:00Z')],
			timestamp: '2026-08-14T10:00:43Z'
		});

		expect(liveCalls.get('a')?.status).toBe('completed');
	});

	it('prunes calls that ended while the socket was down', async () => {
		const { liveCalls } = await connectedStores();

		deliver(sockets[0], {
			type: 'active_calls',
			calls: [liveCallFrame('a', '2026-08-14T10:00:00Z'), liveCallFrame('b', '2026-08-14T10:01:00Z')],
			timestamp: '2026-08-14T10:01:01Z'
		});
		expect(liveCalls.sorted.map((c) => c.id)).toEqual(['b', 'a']);

		mockGetLiveCalls.mockResolvedValue([liveCallFrame('b', '2026-08-14T10:01:00Z')]);
		sockets[0].onclose?.({ code: 1006 });
		await vi.advanceTimersByTimeAsync(5000);
		sockets[1].onopen?.();
		deliver(sockets[1], {
			type: 'active_calls',
			calls: [liveCallFrame('b', '2026-08-14T10:01:00Z')],
			timestamp: '2026-08-14T10:02:00Z'
		});
		await vi.advanceTimersByTimeAsync(500);

		expect(liveCalls.sorted.map((c) => c.id)).toEqual(['b']);
	});

	it('survives a failing snapshot fetch without losing socket state', async () => {
		mockGetLiveCalls.mockRejectedValue(new Error('502'));
		const consoleError = vi.spyOn(console, 'error').mockImplementation(() => {});
		const { liveCalls } = await connectedStores();

		deliver(sockets[0], {
			type: 'active_calls',
			calls: [liveCallFrame('a', '2026-08-14T10:00:00Z')],
			timestamp: '2026-08-14T10:00:01Z'
		});
		await vi.advanceTimersByTimeAsync(0);

		expect(liveCalls.sorted.map((c) => c.id)).toEqual(['a']);
		consoleError.mockRestore();
	});

	it('clears state and stops reducing once stopped', async () => {
		const { liveCalls } = await connectedStores();

		deliver(sockets[0], {
			type: 'active_calls',
			calls: [liveCallFrame('a', '2026-08-14T10:00:00Z')],
			timestamp: '2026-08-14T10:00:01Z'
		});
		expect(liveCalls.sorted).toHaveLength(1);

		liveCalls.stop();
		expect(liveCalls.sorted).toEqual([]);

		deliver(sockets[0], {
			type: 'call_started',
			call_id: 'b',
			data: { called_number: '+79990000002', direction: 'outgoing', started_at: '2026-08-14T10:03:00Z' },
			timestamp: '2026-08-14T10:03:00Z'
		});

		expect(liveCalls.sorted).toEqual([]);
	});

	it('does not fire a pending removal after stop', async () => {
		const { liveCalls } = await connectedStores();

		deliver(sockets[0], {
			type: 'call_started',
			call_id: 'a',
			data: { called_number: '+79990000001', direction: 'outgoing', started_at: '2026-08-14T10:00:00Z' },
			timestamp: '2026-08-14T10:00:00Z'
		});
		deliver(sockets[0], {
			type: 'call_ended',
			call_id: 'a',
			data: { duration: 10, status: 'completed' },
			timestamp: '2026-08-14T10:00:10Z'
		});

		liveCalls.stop();
		liveCalls.start();
		await vi.advanceTimersByTimeAsync(COMPLETED_CALL_REMOVAL_DELAY_MS);

		deliver(sockets[0], {
			type: 'call_started',
			call_id: 'a',
			data: { called_number: '+79990000001', direction: 'outgoing', started_at: '2026-08-14T10:05:00Z' },
			timestamp: '2026-08-14T10:05:00Z'
		});

		expect(liveCalls.has('a')).toBe(true);
	});
});
