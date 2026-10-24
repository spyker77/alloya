import { existsSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';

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

// Recorded by backend/tests/e2e/test_live_events.py from a REAL inbound call over the full stack.
// Re-record with: RECORD_LIVE_TAPE=1 make e2e-live
const TAPE_PATH = resolve(__dirname, '../../../../backend/tests/e2e/tapes/live_events.json');

interface TapedFrame {
	type: string;
	call_id?: string;
	[key: string]: unknown;
}

function loadTape(): TapedFrame[] {
	if (!existsSync(TAPE_PATH)) {
		throw new Error(
			`no live-event tape at ${TAPE_PATH}. It is a committed fixture recorded from the real stack — ` +
				`restore it from git, or re-record with: RECORD_LIVE_TAPE=1 make e2e-live`
		);
	}
	return JSON.parse(readFileSync(TAPE_PATH, 'utf8')).frames as TapedFrame[];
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

async function replay(frames: TapedFrame[]) {
	const { liveWebSocket } = await import('#lib/stores/websocket.svelte.js');
	const { liveCalls } = await import('#lib/stores/live-calls.svelte.js');
	liveWebSocket.connect();
	liveCalls.start();
	await vi.advanceTimersByTimeAsync(0);
	sockets[0].onopen?.();
	for (const frame of frames) {
		sockets[0].onmessage?.({ data: JSON.stringify(frame) });
	}
	return liveCalls;
}

describe('LiveCallsStore against a tape recorded from a real call', () => {
	const tape = loadTape();
	const started = tape.find((f) => f.type === 'call_started');
	const callId = started?.call_id ?? '';

	it('recorded a complete call, so the replay below is not vacuous', () => {
		expect(tape.map((f) => f.type)).toEqual(
			expect.arrayContaining(['active_calls', 'call_started', 'transcript_update', 'call_ended'])
		);
		expect(callId).not.toBe('');
	});

	it('turns the real call_started frame into a tracked active call', async () => {
		const upToStart = tape.slice(0, tape.findIndex((f) => f.type === 'call_started') + 1);
		const liveCalls = await replay(upToStart);

		const call = liveCalls.get(callId);
		expect(call).toBeDefined();
		expect(call?.calledNumber).toBeTruthy();
		expect(call?.calledNumber).not.toBe('unknown');
		expect(call?.direction).toBeTruthy();
		expect(Number.isNaN(call?.startTime.getTime())).toBe(false);
		expect(liveCalls.activeCount).toBe(1);
	});

	it('builds a non-empty transcript from the real transcript_update frames', async () => {
		const upToEnd = tape.filter((f) => f.type !== 'call_ended');
		const liveCalls = await replay(upToEnd);

		const messages = liveCalls.get(callId)?.messages ?? [];
		expect(messages.length).toBeGreaterThan(0);
		expect(messages.every((msg) => typeof msg.content === 'string')).toBe(true);
		expect(messages.some((msg) => msg.content.trim().length > 0)).toBe(true);
		expect(messages.every((msg) => Boolean(msg.speaker))).toBe(true);
	});

	it('retires the call on the real call_ended frame and drops it after the grace window', async () => {
		const liveCalls = await replay(tape);

		expect(liveCalls.get(callId)?.status).not.toBe('processing');
		expect(liveCalls.activeCount).toBe(0);
		expect(liveCalls.has(callId)).toBe(true);

		await vi.advanceTimersByTimeAsync(COMPLETED_CALL_REMOVAL_DELAY_MS);

		expect(liveCalls.has(callId)).toBe(false);
	});

	it('reads the real offset-suffixed started_at as the same UTC instant, not a local-time shift', async () => {
		const liveCalls = await replay(tape.filter((f) => f.type !== 'call_ended'));
		const startedAt = (started?.data as { started_at?: string }).started_at as string;

		expect(startedAt).toMatch(/[Z+-]\d{2}:?\d{2}$/);
		expect(liveCalls.get(callId)?.startTime.getTime()).toBe(new Date(startedAt).getTime());
	});

	it('survives the null status the real backend sends on call_started', async () => {
		expect((started?.data as { status?: string | null }).status ?? null).toBeNull();

		const liveCalls = await replay(tape.filter((f) => f.type !== 'call_ended'));

		expect(liveCalls.get(callId)?.status).toBe('processing');
		expect(liveCalls.activeCount).toBe(1);
	});
});
