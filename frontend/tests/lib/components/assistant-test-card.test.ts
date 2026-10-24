import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import AssistantTestCard from '#lib/components/assistant-test-card/AssistantTestCard.svelte';
import * as m from '#lib/i18n/messages-dashboard.js';
import { openSocket } from '#lib/utils/socket.js';

vi.mock('#lib/utils/socket.js', () => ({ openSocket: vi.fn(), closeSocket: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({
	getPlaygroundWebSocketUrl: () => 'ws://localhost/playground',
	getToken: () => 'test',
	tryRefresh: vi.fn()
}));
vi.mock('#lib/utils/metrika.js', () => ({ reachGoal: vi.fn(), MetrikaGoal: { TestCallStarted: 'test' } }));

class Source {
	buffer: { duration: number } | null = null;
	onended: (() => void) | null = null;
	connect() {}
	start() {}
	stop() {}
}

class AudioContextFake {
	currentTime = 1;
	state = 'running';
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
		return { duration: samples / rate, copyToChannel() {} };
	}
	createBufferSource() {
		const source = new Source();
		this.sources.push(source);
		return source;
	}
	resume() {}
	close() {}
}

let component: ReturnType<typeof mount>;
let contexts: AudioContextFake[];
let sent: Array<Record<string, unknown>>;
let socket: { readyState: number; send: (data: string) => void; onmessage?: (event: { data: string }) => void };

function emit(frame: Record<string, unknown>) {
	socket.onmessage?.({ data: JSON.stringify(frame) });
	flushSync();
}

beforeEach(async () => {
	contexts = [];
	sent = [];
	socket = { readyState: WebSocket.OPEN, send: (data) => sent.push(JSON.parse(data)) };
	vi.mocked(openSocket).mockReturnValue(socket as unknown as WebSocket);
	vi.stubGlobal(
		'AudioContext',
		class extends AudioContextFake {
			constructor() {
				super();
				contexts.push(this);
			}
		}
	);
	vi.stubGlobal(
		'AudioWorkletNode',
		class {
			port = { onmessage: null };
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
	const voice = [...target.querySelectorAll('button')].find((button) =>
		button.textContent?.includes(m.playground_webcall())
	);
	expect(voice).toBeDefined();
	voice!.click();
	flushSync();
	emit({ type: 'session.started' });
	await vi.waitFor(() => expect(contexts[0].audioWorklet.addModule).toHaveBeenCalled());
});

afterEach(async () => {
	await unmount(component);
	document.body.replaceChildren();
	vi.unstubAllGlobals();
});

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
		const playerContext = contexts[1];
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
		expect(sent.at(-2)).toMatchObject({ type: 'playback_position', item_id: 'next', played_ms: 1000, stopped: false });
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
			const ctx = contexts[1];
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
	const ctx = contexts[1];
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
