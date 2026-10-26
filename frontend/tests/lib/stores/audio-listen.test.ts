import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Mock } from 'vitest';

const { mockGetToken, mockGetListenWebSocketUrl, playMock, prepareMock, destroyMock, volumeSetter, remainingSeconds } =
	vi.hoisted(() => ({
		mockGetToken: vi.fn(),
		mockGetListenWebSocketUrl: vi.fn(),
		playMock: vi.fn(),
		prepareMock: vi.fn(),
		destroyMock: vi.fn(),
		volumeSetter: vi.fn(),
		remainingSeconds: vi.fn(() => 0)
	}));

vi.mock('#lib/api/client.js', () => ({
	getToken: mockGetToken,
	getListenWebSocketUrl: mockGetListenWebSocketUrl
}));

vi.mock('#lib/utils/pcm-player.js', () => {
	class FakePCMPlayer {
		play = playMock;
		prepare = prepareMock;
		destroy = destroyMock;
		remainingPlaybackSeconds = remainingSeconds();
		get volume() {
			return 1;
		}
		set volume(v: number) {
			volumeSetter(v);
		}
	}
	return { PCMPlayer: FakePCMPlayer };
});

import { AudioListenStore } from '#lib/stores/audio-listen.svelte.js';

interface FakeSocket {
	url: string;
	protocols: string[];
	onopen: ((ev?: unknown) => void) | null;
	onmessage: ((ev: { data: string }) => void) | null;
	onerror: (() => void) | null;
	onclose: ((ev: { code: number }) => void) | null;
	close: Mock;
}

let sockets: FakeSocket[] = [];

class FakeWS {
	url: string;
	protocols: string[];
	onopen: FakeSocket['onopen'] = null;
	onmessage: FakeSocket['onmessage'] = null;
	onerror: FakeSocket['onerror'] = null;
	onclose: FakeSocket['onclose'] = null;
	close = vi.fn();

	constructor(url: string, protocols: string[] = []) {
		this.url = url;
		this.protocols = protocols;
		sockets.push(this as unknown as FakeSocket);
	}
}

beforeEach(() => {
	sockets = [];
	playMock.mockReset();
	prepareMock.mockReset().mockResolvedValue(undefined);
	destroyMock.mockReset();
	volumeSetter.mockReset();
	mockGetToken.mockReset();
	mockGetListenWebSocketUrl.mockReset();

	mockGetToken.mockReturnValue('access-tok');
	mockGetListenWebSocketUrl.mockReturnValue('ws://test/listen/abc');

	vi.stubGlobal('WebSocket', FakeWS);
});

afterEach(() => {
	vi.unstubAllGlobals();
});

describe('AudioListenStore', () => {
	it('starts disconnected', () => {
		const store = new AudioListenStore();
		expect(store.status).toBe('disconnected');
		expect(store.isListening).toBe(false);
	});

	it('opens a WS with bearer subprotocol and transitions through connecting → connected', async () => {
		const store = new AudioListenStore();
		await store.connect('call-1');

		expect(sockets).toHaveLength(1);
		expect(sockets[0].protocols).toEqual(['access_token.access-tok', 'alloya.v1']);
		expect(store.status).toBe('connecting');

		sockets[0].onopen?.();
		sockets[0].onmessage?.({ data: JSON.stringify({ type: 'listening_started', call_id: 'call-1' }) });
		expect(store.status).toBe('connected');
		expect(store.isListening).toBe(true);
	});

	it('connects without auth subprotocol when no token is present', async () => {
		mockGetToken.mockReturnValue(null);
		const store = new AudioListenStore();
		await store.connect('call-1');

		expect(sockets[0].protocols).toEqual([]);
	});

	it('routes audio frames to the PCM player and ignores other event types', async () => {
		const store = new AudioListenStore();
		await store.connect('call-1');
		sockets[0].onopen?.();
		sockets[0].onmessage?.({ data: JSON.stringify({ type: 'listening_started', call_id: 'call-1' }) });

		sockets[0].onmessage?.({ data: JSON.stringify({ type: 'audio', audio: 'b64' }) });
		expect(playMock).toHaveBeenCalledWith('b64');

		sockets[0].onmessage?.({ data: JSON.stringify({ type: 'listening_started', call_id: 'call-1' }) });
		expect(playMock).toHaveBeenCalledTimes(1);
	});

	it('waits for buffered audio to finish before disconnecting on call_ended', async () => {
		vi.useFakeTimers();
		remainingSeconds.mockReturnValue(2);
		const store = new AudioListenStore();
		await store.connect('call-1');
		sockets[0].onopen?.();
		sockets[0].onmessage?.({ data: JSON.stringify({ type: 'listening_started', call_id: 'call-1' }) });

		sockets[0].onmessage?.({ data: JSON.stringify({ type: 'call_ended' }) });

		expect(destroyMock).not.toHaveBeenCalled();

		vi.advanceTimersByTime(2200);

		expect(destroyMock).toHaveBeenCalled();
		remainingSeconds.mockReturnValue(0);
		vi.useRealTimers();
	});

	it('an ended call draining its audio never stops listening to the next call', async () => {
		vi.useFakeTimers();
		remainingSeconds.mockReturnValue(2);
		const store = new AudioListenStore();
		await store.connect('call-1');
		sockets[0].onmessage?.({ data: JSON.stringify({ type: 'listening_started', call_id: 'call-1' }) });
		sockets[0].onmessage?.({ data: JSON.stringify({ type: 'call_ended' }) });

		await store.connect('call-2');
		sockets[1].onmessage?.({ data: JSON.stringify({ type: 'listening_started', call_id: 'call-2' }) });
		vi.advanceTimersByTime(2200);

		expect(store.isListening).toBe(true);
		expect(sockets[1].close).not.toHaveBeenCalled();
		remainingSeconds.mockReturnValue(0);
		vi.useRealTimers();
	});

	it('disconnects when receiving call_ended', async () => {
		const store = new AudioListenStore();
		await store.connect('call-1');
		sockets[0].onopen?.();
		sockets[0].onmessage?.({ data: JSON.stringify({ type: 'listening_started', call_id: 'call-1' }) });

		sockets[0].onmessage?.({ data: JSON.stringify({ type: 'call_ended' }) });

		expect(destroyMock).toHaveBeenCalled();
		expect(store.status).toBe('disconnected');
	});

	it('logs and ignores malformed messages', async () => {
		const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
		const store = new AudioListenStore();
		await store.connect('call-1');
		sockets[0].onopen?.();
		sockets[0].onmessage?.({ data: JSON.stringify({ type: 'listening_started', call_id: 'call-1' }) });

		sockets[0].onmessage?.({ data: 'not-json' });

		expect(errSpy).toHaveBeenCalled();
		expect(store.status).toBe('connected'); // still alive
	});

	it('reports a socket error and lets the following close carry the code', async () => {
		const store = new AudioListenStore();
		await store.connect('call-1');
		sockets[0].onerror?.();

		expect(store.error).not.toBeNull();

		sockets[0].onclose?.({ code: 1006 });

		expect(store.status).toBe('disconnected');
	});

	it('surfaces an unavailable live stream by its close code', async () => {
		const store = new AudioListenStore();
		await store.connect('call-1');
		sockets[0].onclose?.({ code: 4503 });

		expect(store.error).toBe('Прослушивание недоступно');
	});

	it('stays silent when the call simply ended', async () => {
		const store = new AudioListenStore();
		await store.connect('call-1');
		sockets[0].onclose?.({ code: 4010 });

		expect(store.error).toBeNull();
	});

	it('detaches all handlers and closes with code 1000 on disconnect', async () => {
		const store = new AudioListenStore();
		await store.connect('call-1');
		sockets[0].onopen?.();
		sockets[0].onmessage?.({ data: JSON.stringify({ type: 'listening_started', call_id: 'call-1' }) });
		const sock = sockets[0];

		store.disconnect();

		expect(sock.onopen).toBeNull();
		expect(sock.onmessage).toBeNull();
		expect(sock.onerror).toBeNull();
		expect(sock.onclose).toBeNull();
		expect(sock.close).toHaveBeenCalledWith(1000, expect.any(String));
		expect(store.status).toBe('disconnected');
	});

	it('reconnect closes the prior socket before opening a new one', async () => {
		const store = new AudioListenStore();
		await store.connect('call-1');
		sockets[0].onopen?.();
		sockets[0].onmessage?.({ data: JSON.stringify({ type: 'listening_started', call_id: 'call-1' }) });
		await store.connect('call-2');

		expect(sockets).toHaveLength(2);
		expect(sockets[0].close).toHaveBeenCalled();
	});

	it('clamps volume to [0, 1] and forwards to the active player', async () => {
		const store = new AudioListenStore();
		await store.connect('call-1');
		sockets[0].onopen?.();
		sockets[0].onmessage?.({ data: JSON.stringify({ type: 'listening_started', call_id: 'call-1' }) });

		store.volume = 0.4;
		expect(store.volume).toBe(0.4);
		expect(volumeSetter).toHaveBeenLastCalledWith(0.4);

		store.volume = 5;
		expect(store.volume).toBe(1);

		store.volume = -2;
		expect(store.volume).toBe(0);
	});

	it('volume can be set before any connection (no player to forward to)', () => {
		const store = new AudioListenStore();
		store.volume = 0.25;
		expect(store.volume).toBe(0.25);
		expect(volumeSetter).not.toHaveBeenCalled();
	});

	it('onclose transitions back to disconnected', async () => {
		const store = new AudioListenStore();
		await store.connect('call-1');
		sockets[0].onopen?.();
		sockets[0].onmessage?.({ data: JSON.stringify({ type: 'listening_started', call_id: 'call-1' }) });
		sockets[0].onclose?.({ code: 1000 });

		expect(store.status).toBe('disconnected');
	});
});

it.each(['resume', 'cancel', 'replace', 'failure'])('owns pending playback preparation across %s', async (outcome) => {
	const pending = Promise.withResolvers<void>();
	prepareMock.mockReturnValueOnce(pending.promise);
	const store = new AudioListenStore();
	const connecting = store.connect('call-1');
	expect(store.status).toBe('connecting');
	expect(sockets).toHaveLength(0);
	if (outcome === 'cancel') store.disconnect();
	if (outcome === 'replace') await store.connect('call-2');
	if (outcome === 'failure') pending.reject(new Error('device unavailable'));
	else pending.resolve();
	await connecting;
	expect(sockets).toHaveLength(outcome === 'resume' || outcome === 'replace' ? 1 : 0);
	if (outcome === 'resume' || outcome === 'replace') {
		sockets[0].onmessage?.({
			data: JSON.stringify({ type: 'listening_started', call_id: outcome === 'resume' ? 'call-1' : 'call-2' })
		});
		sockets[0].onmessage?.({ data: JSON.stringify({ type: 'audio', audio: 'first-chunk' }) });
		expect(store.isListening).toBe(true);
		expect(playMock).toHaveBeenCalledExactlyOnceWith('first-chunk');
	} else {
		expect(store.status).toBe('disconnected');
		expect(store.error === null).toBe(outcome === 'cancel');
	}
});
