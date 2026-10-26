import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import AssistantTestCard from '#lib/components/assistant-test-card/AssistantTestCard.svelte';
import * as m from '#lib/i18n/messages-dashboard.js';
import { closeSocket, openSocket } from '#lib/utils/socket.js';

vi.mock('#lib/utils/socket.js', () => ({ openSocket: vi.fn(), closeSocket: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({
	getPlaygroundWebSocketUrl: () => 'ws://localhost/playground',
	getToken: () => 'test',
	tryRefresh: vi.fn()
}));
vi.mock('#lib/utils/metrika.js', () => ({ reachGoal: vi.fn(), MetrikaGoal: { TestCallStarted: 'test' } }));

class Source {
	buffer: { duration: number; samples: Float32Array } | null = null;
	onended: (() => void) | null = null;
	connect() {}
	start = vi.fn();
	stop = vi.fn();
}

class AudioContextFake {
	currentTime = 1;
	state: AudioContextState = 'running';
	destination = {};
	sources: Source[] = [];
	audioWorklet = { addModule: vi.fn().mockResolvedValue(undefined) };
	createMediaStreamSource() {
		return { connect() {} };
	}
	createGain() {
		return { connect() {}, gain: { value: 1 } };
	}
	createBuffer(_channels: number, samples: number, rate: number) {
		const data = new Float32Array(samples);
		return { duration: samples / rate, samples: data, copyToChannel: (values: Float32Array) => data.set(values) };
	}
	createBufferSource() {
		const source = new Source();
		this.sources.push(source);
		return source;
	}
	resume = vi.fn(async () => {
		this.state = 'running';
	});
	close = vi.fn(() => {
		this.state = 'closed';
	});
}

let component: ReturnType<typeof mount> | null;
let contexts: AudioContextFake[];
let sent: Array<Record<string, unknown>>;
interface FakeSocket {
	readyState: number;
	send: (data: string) => void;
	onmessage?: ((event: { data: string }) => void) | null;
	onclose?: ((event: { code: number }) => void) | null;
	close: ReturnType<typeof vi.fn>;
}
let socket: FakeSocket;
let configureContext: (context: AudioContextFake) => void;
let worklets: Array<{ port: { onmessage: ((event: { data: ArrayBuffer }) => void) | null } }>;

function selectMode(label: string) {
	const button = [...document.querySelectorAll('button')].find((entry) => entry.textContent?.includes(label));
	expect(button).toBeDefined();
	button!.click();
	flushSync();
}

async function connect() {
	const previousConnections = vi.mocked(openSocket).mock.calls.length;
	selectMode(m.playground_webcall());
	await vi.waitFor(() => expect(openSocket).toHaveBeenCalledTimes(previousConnections + 1));
	emit({ type: 'session.started' });
	await vi.waitFor(() =>
		expect(contexts.some((context) => context.audioWorklet.addModule.mock.calls.length)).toBe(true)
	);
}

function emit(frame: Record<string, unknown>) {
	socket.onmessage?.({ data: JSON.stringify(frame) });
	flushSync();
}

beforeEach(() => {
	contexts = [];
	sent = [];
	worklets = [];
	configureContext = () => {};
	vi.mocked(openSocket).mockReset();
	vi.mocked(closeSocket).mockImplementation((target) => {
		target.onmessage = null;
		target.onclose = null;
		target.close();
	});
	vi.mocked(openSocket).mockImplementation(() => {
		socket = { readyState: WebSocket.OPEN, send: (data) => sent.push(JSON.parse(data)), close: vi.fn() };
		return socket as unknown as WebSocket;
	});
	vi.stubGlobal(
		'AudioContext',
		class extends AudioContextFake {
			constructor() {
				super();
				contexts.push(this);
				configureContext(this);
			}
		}
	);
	vi.stubGlobal(
		'AudioWorkletNode',
		class {
			port = { onmessage: null };
			constructor() {
				worklets.push(this);
			}
			connect() {}
		}
	);
	Object.defineProperty(navigator, 'mediaDevices', {
		configurable: true,
		value: {
			getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [{ stop() {} }] })
		}
	});
	const target = document.createElement('div');
	document.body.append(target);
	component = mount(AssistantTestCard, { target, props: { assistantId: 'assistant', onclose: vi.fn() }, intro: false });
	flushSync();
});

afterEach(async () => {
	if (component) await unmount(component);
	document.body.replaceChildren();
	vi.unstubAllGlobals();
	vi.useRealTimers();
});

describe('connected playground', () => {
	beforeEach(connect);

	it('amends the exact interrupted reply without replacing the specialist answer', () => {
		emit({ type: 'transcript', speaker: 'assistant', text: 'Первый ответ', sequence: 4 });
		emit({ type: 'handoff', assistant: 'Продажи' });
		emit({ type: 'transcript', speaker: 'assistant', text: 'Второй ответ', sequence: 6 });
		const correction = {
			type: 'transcript',
			speaker: 'assistant',
			text: 'Первый ответ',
			interrupted: true,
			sequence: 4,
			replaces_open_turn: true
		};
		emit(correction);
		emit(correction);
		const text = document.body.textContent ?? '';
		expect(text.match(/Первый ответ/g)).toHaveLength(1);
		expect(text.match(/Прервано/g)).toHaveLength(1);
		expect(text.match(/Второй ответ/g)).toHaveLength(1);
		expect(text.indexOf('Первый ответ')).toBeLessThan(text.indexOf('Второй ответ'));
	});

	it('replaces the speaking indicator with interruption state and later recovered words', () => {
		emit({ type: 'transcript', speaker: 'assistant', text: '', sequence: 4 });
		expect(document.querySelector('[role="status"][aria-label="Ассистент говорит"]')).not.toBeNull();
		emit({ type: 'transcript', speaker: 'assistant', text: '', sequence: 4, interrupted: true });
		expect(document.querySelector('[role="status"][aria-label="Ассистент говорит"]')).toBeNull();
		expect(document.body.textContent).toContain('Прервано');
		emit({ type: 'transcript', speaker: 'assistant', text: 'Консультация стоит', sequence: 4, interrupted: true });
		expect(document.body.textContent).toContain('Консультация стоит');
		expect(document.body.textContent?.match(/Прервано/g)).toHaveLength(1);
	});

	it.each(['stop_playback', 'user_speaking', 'natural'])(
		'balances real PCM playback on %s and accepts the next answer',
		(stop) => {
			const audio = btoa('\0'.repeat(48_000));
			emit({ type: 'audio', audio, item_id: 'first' });
			expect(sent.filter((frame) => frame.type === 'playback')).toEqual([{ type: 'playback', active: true }]);
			const playerContext = contexts.find((context) => context.sources.length)!;
			playerContext.currentTime = stop === 'natural' ? 2 : 1.2;
			if (stop === 'natural') playerContext.sources[0].onended?.();
			else emit({ type: stop, speaking: true });
			expect(sent.at(-2)).toMatchObject({ type: 'playback_position', item_id: 'first', stopped: stop !== 'natural' });
			expect(sent.at(-1)).toEqual({ type: 'playback', active: false });

			emit({ type: 'audio', audio, item_id: 'next' });
			playerContext.currentTime += 1;
			playerContext.sources[1].onended?.();
			expect(sent.filter((frame) => frame.type === 'playback').map((frame) => frame.active)).toEqual([
				true,
				false,
				true,
				false
			]);
			expect(sent.at(-2)).toMatchObject({
				type: 'playback_position',
				item_id: 'next',
				played_ms: 1000,
				stopped: false
			});
		}
	);

	it('places a turn published after the reply that interrupted it at its own sequence', () => {
		emit({ type: 'transcript', speaker: 'assistant', text: 'Добрый день', sequence: 0 });
		emit({ type: 'transcript', speaker: 'user', text: 'Перебиваю', sequence: 2 });
		emit({ type: 'transcript', speaker: 'assistant', text: 'Ответ, который перебили', sequence: 1, interrupted: true });
		const text = document.body.textContent ?? '';
		expect(text.indexOf('Ответ, который перебили')).toBeLessThan(text.indexOf('Перебиваю'));
	});

	it.each(['stop_playback', 'user_speaking'])(
		'reports native and injected item positions before inactivity on %s, before, during and after injected playback',
		(stop) => {
			const audio = btoa('\0'.repeat(48_000));
			for (const [elapsed, firstMs, injectedMs, nextMs] of [
				[0.25, 250, 0, 0],
				[1.25, 1000, 250, 0],
				[2.25, 1000, 1000, 250]
			]) {
				sent.length = 0;
				emit({ type: 'audio', audio, item_id: 'first' });
				const ctx = contexts.find((context) => context.sources.length)!;
				const started = ctx.currentTime;
				emit({ type: 'audio', audio, injected: true, item_id: 'injected' });
				emit({ type: 'audio', audio, item_id: 'next' });
				ctx.currentTime = started + elapsed;
				emit({ type: stop, speaking: true });
				expect(sent).toEqual([
					{ type: 'playback', active: true },
					{ type: 'playback_position', item_id: 'first', played_ms: firstMs, stopped: true },
					{ type: 'playback_position', item_id: 'injected', played_ms: injectedMs, stopped: true },
					{ type: 'playback_position', item_id: 'next', played_ms: nextMs, stopped: true },
					{ type: 'playback', active: false }
				]);
			}
		}
	);

	it('keeps native, identified and anonymous injected audio active until natural drain and reports identified items', () => {
		const audio = btoa('\0'.repeat(48_000));
		emit({ type: 'audio', audio, item_id: 'first' });
		emit({ type: 'audio', audio, injected: true, item_id: 'injected' });
		emit({ type: 'audio', audio, injected: true });
		emit({ type: 'audio', audio, item_id: 'next' });
		const ctx = contexts.find((context) => context.sources.length)!;
		ctx.currentTime = 2;
		ctx.sources[0].onended?.();
		expect(sent).toEqual([{ type: 'playback', active: true }]);
		ctx.currentTime = 3;
		ctx.sources[1].onended?.();
		expect(sent).toEqual([{ type: 'playback', active: true }]);
		ctx.currentTime = 4;
		ctx.sources[2].onended?.();
		expect(sent).toEqual([{ type: 'playback', active: true }]);
		ctx.currentTime = 5;
		ctx.sources[3].onended?.();
		expect(sent).toEqual([
			{ type: 'playback', active: true },
			{ type: 'playback_position', item_id: 'first', played_ms: 1000, stopped: false },
			{ type: 'playback_position', item_id: 'injected', played_ms: 1000, stopped: false },
			{ type: 'playback_position', item_id: 'next', played_ms: 1000, stopped: false },
			{ type: 'playback', active: false }
		]);
	});
});

describe('browser startup', () => {
	it('plays the greeting arriving immediately after session.started', async () => {
		selectMode(m.playground_webcall());
		await vi.waitFor(() => expect(openSocket).toHaveBeenCalledTimes(1));
		emit({ type: 'session.started' });
		emit({ type: 'audio', item_id: 'greeting', audio: btoa(String.fromCharCode(0, 64, 0, 192)) });
		expect(contexts.flatMap((context) => context.sources.flatMap((source) => [...source.buffer!.samples]))).toEqual([
			0.5, -0.5
		]);
	});

	it.each(['permission', 'worklet', 'playback resume', 'capture resume'])(
		'keeps the first greeting samples when %s finishes late',
		async (boundary) => {
			const pending = Promise.withResolvers<void>();
			if (boundary === 'permission') {
				vi.mocked(navigator.mediaDevices.getUserMedia).mockImplementation(async () => {
					await pending.promise;
					return { getTracks: () => [] } as unknown as MediaStream;
				});
			} else {
				configureContext = (context) => {
					if (boundary === 'worklet') context.audioWorklet.addModule.mockReturnValue(pending.promise);
					else if (contexts.length === (boundary === 'playback resume' ? 1 : 2)) {
						context.state = 'suspended';
						context.resume.mockImplementation(async () => {
							await pending.promise;
							context.state = 'running';
						});
					}
				};
			}
			selectMode(m.playground_webcall());
			await new Promise((resolve) => setTimeout(resolve, 0));
			if (boundary !== 'permission') {
				expect(contexts[1].audioWorklet.addModule).toHaveBeenCalledTimes(1);
			}
			if (boundary.endsWith('resume')) {
				expect(contexts[boundary === 'playback resume' ? 0 : 1].resume).toHaveBeenCalledTimes(1);
			}
			expect(openSocket).not.toHaveBeenCalled();
			pending.resolve();
			await vi.waitFor(() => expect(openSocket).toHaveBeenCalledTimes(1));
			emit({ type: 'session.started' });
			const first = new Int16Array([16384, -16384]);
			const second = new Int16Array([8192, -8192]);
			for (const samples of [first, second]) {
				emit({
					type: 'audio',
					item_id: 'greeting',
					audio: btoa(String.fromCharCode(...new Uint8Array(samples.buffer)))
				});
			}
			const playback = contexts.find((context) => context.sources.length)!;
			expect(playback.sources.flatMap((source) => [...source.buffer!.samples])).toEqual([0.5, -0.5, 0.25, -0.25]);
			expect(playback.sources[0].start).toHaveBeenCalledWith(1);
			expect(playback.sources[1].start).toHaveBeenCalledWith(1 + 2 / 24000);
			expect(sent.filter((frame) => frame.type === 'playback')).toEqual([{ type: 'playback', active: true }]);
		}
	);

	it('never revives an abandoned permission request or cuts off the replacement greeting', async () => {
		const pending = Promise.withResolvers<MediaStream>();
		const stop = vi.fn();
		vi.mocked(navigator.mediaDevices.getUserMedia).mockReturnValueOnce(pending.promise);
		selectMode(m.playground_webcall());
		await vi.waitFor(() => expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1));
		selectMode(m.assistants_testpanel_phone());
		await connect();
		emit({ type: 'audio', item_id: 'replacement', audio: btoa('\0'.repeat(48000)) });
		const playback = contexts.find((context) => context.sources.length)!;
		pending.resolve({ getTracks: () => [{ stop }] } as unknown as MediaStream);
		await vi.waitFor(() => expect(stop).toHaveBeenCalledTimes(1));
		expect(socket.close).not.toHaveBeenCalled();
		expect(playback.sources[0].stop).not.toHaveBeenCalled();
		playback.currentTime = 2;
		playback.sources[0].onended?.();
		expect(sent.at(-2)).toEqual({ type: 'playback_position', item_id: 'replacement', played_ms: 1000, stopped: false });
	});
});

it.each(['permission', 'worklet', 'resume'])('ignores a retired %s failure after a mode switch', async (boundary) => {
	const pending = Promise.withResolvers<MediaStream>();
	const stop = vi.fn();
	vi.mocked(navigator.mediaDevices.getUserMedia).mockResolvedValue({
		getTracks: () => [{ stop }]
	} as unknown as MediaStream);
	if (boundary === 'permission') vi.mocked(navigator.mediaDevices.getUserMedia).mockReturnValueOnce(pending.promise);
	else
		configureContext = (context) => {
			if (boundary === 'worklet') context.audioWorklet.addModule.mockReturnValue(pending.promise);
			else {
				context.state = 'suspended';
				context.resume.mockImplementation(async () => {
					await pending.promise;
				});
			}
		};
	selectMode(m.playground_webcall());
	await vi.waitFor(() => expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalled());
	if (boundary === 'worklet') {
		await vi.waitFor(() =>
			expect(contexts.some((context) => context.audioWorklet.addModule.mock.calls.length)).toBe(true)
		);
	}
	if (boundary === 'resume') {
		await vi.waitFor(() => expect(contexts.some((context) => context.resume.mock.calls.length)).toBe(true));
	}
	const retired = [...contexts];
	selectMode(m.assistants_testpanel_phone());
	configureContext = () => {};
	await connect();
	pending.reject(new DOMException('device unavailable', 'NotAllowedError'));
	await new Promise((resolve) => setTimeout(resolve, 0));
	flushSync();
	expect(document.body.textContent).not.toContain(m.playground_micdenied());
	expect(socket.close).not.toHaveBeenCalled();
	expect(retired.every((context) => context.state === 'closed')).toBe(true);
});

it('releases a microphone granted after the test card is removed', async () => {
	const pending = Promise.withResolvers<MediaStream>();
	const stop = vi.fn();
	vi.mocked(navigator.mediaDevices.getUserMedia).mockReturnValueOnce(pending.promise);
	selectMode(m.playground_webcall());
	await vi.waitFor(() => expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalled());
	await unmount(component!);
	component = null;
	pending.resolve({ getTracks: () => [{ stop }] } as unknown as MediaStream);
	await vi.waitFor(() => expect(stop).toHaveBeenCalledTimes(1));
	expect(openSocket).not.toHaveBeenCalled();
	expect(contexts.every((context) => context.state === 'closed')).toBe(true);
});

it('sends microphone frames only after the authenticated session starts', async () => {
	selectMode(m.playground_webcall());
	await vi.waitFor(() => expect(openSocket).toHaveBeenCalledTimes(1));
	worklets[0].port.onmessage?.({ data: new Int16Array([16384]).buffer });
	expect(sent).toEqual([]);
	emit({ type: 'session.started' });
	worklets[0].port.onmessage?.({ data: new Int16Array([16384]).buffer });
	expect(sent).toEqual([{ type: 'audio', audio: btoa(String.fromCharCode(0, 64)) }]);
});

it('reconnects with a prepared player and rejects old audio and microphone callbacks', async () => {
	await connect();
	const previous = socket;
	const oldMessage = previous.onmessage;
	const oldCapture = worklets[0].port.onmessage;
	previous.onclose?.({ code: 1006 });
	flushSync();
	selectMode(m.playground_reconnect());
	await vi.waitFor(() => expect(openSocket).toHaveBeenCalledTimes(2));
	emit({ type: 'session.started' });
	const audio = btoa(String.fromCharCode(0, 64));
	oldMessage?.({ data: JSON.stringify({ type: 'audio', item_id: 'stale', audio }) });
	oldCapture?.({ data: new Int16Array([16384]).buffer });
	emit({ type: 'audio', item_id: 'new', audio });
	expect(contexts.flatMap((context) => context.sources.flatMap((source) => [...source.buffer!.samples]))).toEqual([
		0.5
	]);
	expect(sent.filter((frame) => frame.type === 'audio')).toEqual([]);
});

it('does not let an old greeting drain timer disconnect a new browser session', async () => {
	await connect();
	emit({ type: 'audio', item_id: 'old', audio: btoa('\0'.repeat(48000)) });
	vi.useFakeTimers();
	emit({ type: 'call_ended' });
	selectMode(m.assistants_testpanel_phone());
	await connect();
	const current = socket;
	vi.advanceTimersByTime(2000);
	expect(current.close).not.toHaveBeenCalled();
	emit({ type: 'audio', item_id: 'new', audio: btoa(String.fromCharCode(0, 64)) });
	expect(contexts.at(-2)!.sources[0].buffer!.samples[0]).toBe(0.5);
});
