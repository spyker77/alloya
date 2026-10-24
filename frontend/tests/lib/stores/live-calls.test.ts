import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Mock } from 'vitest';

const { mockGetToken, mockTryRefresh, mockGetLiveCalls } = vi.hoisted(() => ({
	mockGetToken: vi.fn(),
	mockTryRefresh: vi.fn(),
	mockGetLiveCalls: vi.fn()
}));

vi.mock('#lib/api/client.js', () => ({
	getLiveWebSocketUrl: () => 'ws://test/api/live/ws',
	getToken: mockGetToken,
	tryRefresh: mockTryRefresh
}));

vi.mock('#lib/api/generated/index.js', async (importOriginal) => ({
	...(await importOriginal<typeof import('#lib/api/generated/index.js')>()),
	getLiveCalls: mockGetLiveCalls
}));

vi.mock('#lib/i18n/messages-shared.js', () => ({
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
	const { liveWebSocket } = await import('#lib/stores/websocket.svelte.js');
	const { liveCalls } = await import('#lib/stores/live-calls.svelte.js');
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

	it('shows the inbound caller from REST and both socket snapshot shapes', async () => {
		const data = liveCallFrame('rest', '2026-09-12T10:00:00Z', {
			direction: 'incoming',
			called_number: '+78000000000',
			outgoing_number: '+79990000001'
		});
		mockGetLiveCalls.mockResolvedValue([data]);
		const { liveCalls } = await connectedStores();
		deliver(sockets[0], { type: 'call_started', call_id: 'started', timestamp: data.started_at, data });
		deliver(sockets[0], { type: 'active_calls', calls: [{ ...data, call_id: 'active' }], timestamp: data.started_at });
		for (const id of ['rest', 'started', 'active']) expect(liveCalls.get(id)?.calledNumber).toBe('+79990000001');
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

	it('reconciles a missed end on heartbeat without overlapping reads or erasing a newer event', async () => {
		mockGetLiveCalls.mockResolvedValueOnce([liveCallFrame('old', '2026-09-13T10:00:00Z')]);
		const { liveCalls } = await connectedStores();
		const snapshot = Promise.withResolvers<unknown[]>();
		mockGetLiveCalls.mockReturnValueOnce(snapshot.promise);
		const heartbeat = { type: 'pong', timestamp: '2026-09-13T10:01:00Z' };
		deliver(sockets[0], heartbeat);
		deliver(sockets[0], heartbeat);
		expect(mockGetLiveCalls).toHaveBeenCalledTimes(2);
		deliver(sockets[0], {
			type: 'call_started',
			call_id: 'new',
			data: liveCallFrame('new', heartbeat.timestamp),
			timestamp: heartbeat.timestamp
		});
		snapshot.resolve([]);
		await vi.advanceTimersByTimeAsync(0);
		expect(liveCalls.sorted.map((call) => call.id)).toEqual(['new']);
		const report = vi.spyOn(console, 'error').mockImplementation(() => {});
		mockGetLiveCalls.mockRejectedValueOnce(new Error('unavailable'));
		deliver(sockets[0], heartbeat);
		await vi.advanceTimersByTimeAsync(0);
		expect(liveCalls.sorted.map((call) => call.id)).toEqual(['new']);
		expect(report).toHaveBeenCalledOnce();
		report.mockRestore();
		expect(mockGetLiveCalls).toHaveBeenCalledTimes(3);
		deliver(sockets[0], heartbeat);
		await vi.advanceTimersByTimeAsync(0);
		expect(liveCalls.sorted).toEqual([]);
		expect(mockGetLiveCalls).toHaveBeenCalledTimes(4);
		deliver(sockets[0], heartbeat);
		expect(mockGetLiveCalls).toHaveBeenCalledTimes(4);
		liveCalls.stop();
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

	it('keeps microsecond revisions through snapshots and queued transcript corrections', async () => {
		const revision = (suffix: string) => `2026-09-12T10:00:01.${suffix}Z`;
		const initial = {
			speaker: 'assistant',
			kind: 'speech',
			message: 'Исправленный ответ',
			sequence: 4,
			created_at: '2026-09-12T10:00:00Z',
			updated_at: revision('000200'),
			audio_offset_ms: 1200
		};
		mockGetLiveCalls.mockResolvedValue([liveCallFrame('rest', initial.created_at, { messages: [initial] })]);
		const { liveCalls } = await connectedStores();
		deliver(sockets[0], {
			type: 'active_calls',
			calls: [liveCallFrame('socket', initial.created_at, { messages: [initial] })],
			timestamp: initial.created_at
		});
		for (const callId of ['rest', 'socket']) {
			for (const updatedAt of [revision('000100'), revision('000200'), undefined]) {
				deliver(sockets[0], {
					type: 'transcript_update',
					call_id: callId,
					timestamp: revision('000300'),
					message: { ...initial, message: 'Старый ответ', updated_at: updatedAt, replaces_open_turn: true }
				});
			}
			expect(liveCalls.get(callId)?.messages[0]).toMatchObject({
				content: initial.message,
				updated_at: initial.updated_at,
				audio_offset_ms: 1200
			});
			for (const [content, updatedAt] of [
				['Новый ответ', revision('000300')],
				['Старый ответ', revision('000250')]
			]) {
				deliver(sockets[0], {
					type: 'transcript_update',
					call_id: callId,
					timestamp: revision('000400'),
					message: { speaker: 'assistant', kind: 'speech', message: content, sequence: 4, updated_at: updatedAt }
				});
			}
			expect(liveCalls.get(callId)?.messages).toEqual([
				expect.objectContaining({
					content: 'Новый ответ',
					sequence: 4,
					updated_at: revision('000300'),
					created_at: initial.created_at,
					audio_offset_ms: 1200
				})
			]);
		}
	});

	it('does not roll transcript evidence back when a REST refresh finishes after live events', async () => {
		mockGetLiveCalls.mockResolvedValue([liveCallFrame('a', '2026-09-12T10:00:00Z')]);
		const { liveCalls } = await connectedStores();
		const snapshot = Promise.withResolvers<unknown[]>();
		mockGetLiveCalls.mockReturnValueOnce(snapshot.promise);
		const refresh = liveCalls.refresh();
		for (const [sequence, message] of [
			[4, 'Исправленный ответ'],
			[5, 'Спасибо']
		]) {
			deliver(sockets[0], {
				type: 'transcript_update',
				call_id: 'a',
				timestamp: '2026-09-12T10:00:02Z',
				message: {
					speaker: sequence === 4 ? 'assistant' : 'caller',
					kind: 'speech',
					message,
					sequence,
					updated_at: '2026-09-12T10:00:01.000200Z'
				}
			});
		}
		snapshot.resolve([
			liveCallFrame('a', '2026-09-12T10:00:00Z', {
				messages: [
					{
						speaker: 'assistant',
						kind: 'speech',
						message: 'Старый ответ',
						sequence: 4,
						updated_at: '2026-09-12T10:00:01.000100Z'
					}
				]
			})
		]);
		await refresh;
		expect(liveCalls.get('a')?.messages.map((row) => [row.sequence, row.content])).toEqual([
			[4, 'Исправленный ответ'],
			[5, 'Спасибо']
		]);
	});

	it('merges the production call_started reconnect snapshot without erasing newer speech', async () => {
		const { liveCalls } = await connectedStores();
		const data = liveCallFrame('a', '2026-09-12T10:00:00Z', {
			messages: [
				{
					speaker: 'assistant',
					kind: 'speech',
					message: 'Первый ответ',
					sequence: 4,
					updated_at: '2026-09-12T10:00:01.000100Z'
				}
			]
		});
		const snapshot = { type: 'call_started', call_id: 'a', timestamp: data.started_at, data };
		deliver(sockets[0], snapshot);
		for (const [sequence, message] of [
			[4, 'Исправленный ответ'],
			[5, 'Спасибо']
		]) {
			deliver(sockets[0], {
				type: 'transcript_update',
				call_id: 'a',
				timestamp: data.started_at,
				message: {
					speaker: sequence === 4 ? 'assistant' : 'caller',
					kind: 'speech',
					message,
					sequence,
					updated_at: '2026-09-12T10:00:01.000200Z'
				}
			});
		}
		deliver(sockets[0], snapshot);
		expect(liveCalls.get('a')?.messages.map((row) => [row.sequence, row.content])).toEqual([
			[4, 'Исправленный ответ'],
			[5, 'Спасибо']
		]);
	});

	it('keeps start and end events that arrive during a REST snapshot request', async () => {
		mockGetLiveCalls.mockResolvedValue([
			liveCallFrame('ended', '2026-09-12T10:00:00Z'),
			liveCallFrame('absent', '2026-09-12T10:00:00Z')
		]);
		const { liveCalls } = await connectedStores();
		const snapshot = Promise.withResolvers<unknown[]>();
		mockGetLiveCalls.mockReturnValueOnce(snapshot.promise);
		const refresh = liveCalls.refresh();
		deliver(sockets[0], {
			type: 'call_started',
			call_id: 'new',
			timestamp: '2026-09-12T10:00:01Z',
			data: liveCallFrame('new', '2026-09-12T10:00:01Z')
		});
		deliver(sockets[0], {
			type: 'call_ended',
			call_id: 'ended',
			timestamp: '2026-09-12T10:00:01Z',
			data: { status: 'completed', duration: 25 }
		});
		snapshot.resolve([liveCallFrame('ended', '2026-09-12T10:00:00Z')]);
		await refresh;
		expect(liveCalls.has('new')).toBe(true);
		expect(liveCalls.has('absent')).toBe(false);
		expect(liveCalls.get('ended')).toMatchObject({ status: 'completed', duration: 25 });
		deliver(sockets[0], {
			type: 'call_started',
			call_id: 'ended',
			timestamp: '2026-09-12T10:00:01Z',
			data: liveCallFrame('ended', '2026-09-12T10:00:00Z')
		});
		expect(liveCalls.get('ended')).toMatchObject({ status: 'completed', duration: 25 });
	});

	it.each([true, false])(
		'keeps only the latest requested snapshot when older resolves first: %s',
		async (olderFirst) => {
			const call = liveCallFrame('a', '2026-09-12T10:00:00Z');
			mockGetLiveCalls.mockResolvedValue([call]);
			const { liveCalls } = await connectedStores();
			const older = Promise.withResolvers<unknown[]>();
			const newer = Promise.withResolvers<unknown[]>();
			mockGetLiveCalls.mockReturnValueOnce(older.promise).mockReturnValueOnce(newer.promise);
			const requests = [liveCalls.refresh(), liveCalls.refresh()];
			for (const index of olderFirst ? [0, 1] : [1, 0]) {
				if (index === 0) older.resolve([call]);
				else newer.resolve([]);
				await requests[index];
			}
			expect(liveCalls.sorted).toEqual([]);
			expect(liveCalls.activeCount).toBe(0);
		}
	);

	it('cannot restore an ended call after its removal timer expires during a refresh', async () => {
		const call = liveCallFrame('a', '2026-09-12T10:00:00Z');
		mockGetLiveCalls.mockResolvedValue([call]);
		const { liveCalls } = await connectedStores();
		const snapshot = Promise.withResolvers<unknown[]>();
		mockGetLiveCalls.mockReturnValueOnce(snapshot.promise);
		const refresh = liveCalls.refresh();
		deliver(sockets[0], {
			type: 'call_ended',
			call_id: 'a',
			timestamp: '2026-09-12T10:00:01Z',
			data: { status: 'completed' }
		});
		await vi.advanceTimersByTimeAsync(COMPLETED_CALL_REMOVAL_DELAY_MS);
		expect(liveCalls.has('a')).toBe(false);
		snapshot.resolve([call]);
		await refresh;
		expect(liveCalls.sorted).toEqual([]);
		expect(liveCalls.activeCount).toBe(0);
	});

	it('cannot repopulate the previous session after stopping the store', async () => {
		const { liveCalls } = await connectedStores();
		const snapshot = Promise.withResolvers<unknown[]>();
		mockGetLiveCalls.mockReturnValueOnce(snapshot.promise);
		const refresh = liveCalls.refresh();
		liveCalls.stop();
		snapshot.resolve([liveCallFrame('old-workspace', '2026-09-12T10:00:00Z')]);
		await refresh;
		expect(liveCalls.sorted).toEqual([]);
	});

	it('retains the revision of a newly appended transcript event', async () => {
		const { liveCalls } = await connectedStores();
		deliver(sockets[0], {
			type: 'active_calls',
			calls: [liveCallFrame('a', '2026-09-12T10:00:00Z')],
			timestamp: '2026-09-12T10:00:00Z'
		});
		for (const [content, updatedAt] of [
			['Новый ответ', '2026-09-12T10:00:01.000200Z'],
			['Старый ответ', '2026-09-12T10:00:01.000100Z']
		]) {
			deliver(sockets[0], {
				type: 'transcript_update',
				call_id: 'a',
				timestamp: '2026-09-12T10:00:02Z',
				message: { speaker: 'assistant', kind: 'speech', message: content, sequence: 4, updated_at: updatedAt }
			});
		}
		expect(liveCalls.get('a')?.messages).toEqual([
			expect.objectContaining({ content: 'Новый ответ', sequence: 4, updated_at: '2026-09-12T10:00:01.000200Z' })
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
		for (let elapsed = 0; elapsed < COMPLETED_CALL_REMOVAL_DELAY_MS; elapsed += 15_000) {
			await vi.advanceTimersByTimeAsync(15_000);
			deliver(sockets[0], { type: 'pong', timestamp: '2026-08-14T10:00:40Z' });
		}

		deliver(sockets[0], {
			type: 'call_started',
			call_id: 'a',
			data: { called_number: '+79990000001', direction: 'outgoing', started_at: '2026-08-14T10:05:00Z' },
			timestamp: '2026-08-14T10:05:00Z'
		});

		expect(liveCalls.has('a')).toBe(true);
	});
	it('places a turn published after the reply that interrupted it at its own sequence', async () => {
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
			message: { speaker: 'caller', kind: 'speech', message: 'перебиваю', sequence: 2 },
			timestamp: '2026-08-14T10:00:02Z'
		});
		deliver(sockets[0], {
			type: 'transcript_update',
			call_id: 'a',
			message: {
				speaker: 'assistant',
				kind: 'speech',
				message: 'ответ, который перебили',
				sequence: 1,
				interrupted: true
			},
			timestamp: '2026-08-14T10:00:03Z'
		});

		expect(liveCalls.get('a')?.messages.map((msg) => msg.sequence)).toEqual([1, 2]);
	});
});
