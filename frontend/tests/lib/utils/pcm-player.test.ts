import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Mock } from 'vitest';

import { PCMPlayer } from '#lib/utils/pcm-player.js';

interface FakeBuffer {
	duration: number;
	copyToChannel: Mock;
}

interface FakeSource {
	buffer: FakeBuffer | null;
	connect: Mock;
	start: Mock;
	stop: Mock;
	onended: (() => void) | null;
}

interface FakeContext {
	state: 'running' | 'suspended';
	currentTime: number;
	destination: object;
	sampleRate: number;
	createGain: Mock;
	createBuffer: Mock;
	createBufferSource: Mock;
	resume: Mock;
	close: Mock;
}

let lastContext: FakeContext;
let lastGain: { gain: { value: number }; connect: Mock };
const sourcesCreated: FakeSource[] = [];
const buffersCreated: FakeBuffer[] = [];
let contextsConstructed = 0;

class FakeAudioContext {
	state: 'running' | 'suspended' = 'running';
	currentTime = 0;
	destination = {};
	sampleRate: number;
	createGain: () => { gain: { value: number }; connect: Mock };
	createBuffer: (channels: number, length: number) => FakeBuffer;
	createBufferSource: () => FakeSource;
	resume: () => Promise<void>;
	close: Mock;

	constructor(opts: { sampleRate: number }) {
		contextsConstructed++;
		this.sampleRate = opts.sampleRate;
		lastGain = { gain: { value: 1 }, connect: vi.fn() };
		this.createGain = vi.fn(() => lastGain);
		this.createBuffer = vi.fn((_channels: number, length: number) => {
			const buf: FakeBuffer = { duration: length / opts.sampleRate, copyToChannel: vi.fn() };
			buffersCreated.push(buf);
			return buf;
		});
		this.createBufferSource = vi.fn(() => {
			const src: FakeSource = { buffer: null, connect: vi.fn(), start: vi.fn(), stop: vi.fn(), onended: null };
			sourcesCreated.push(src);
			return src;
		});
		this.resume = vi.fn(async () => {
			this.state = 'running';
		});
		this.close = vi.fn();
		lastContext = this as unknown as FakeContext;
	}
}

beforeEach(() => {
	sourcesCreated.length = 0;
	buffersCreated.length = 0;
	contextsConstructed = 0;
	vi.stubGlobal('AudioContext', FakeAudioContext);
});

afterEach(() => {
	vi.unstubAllGlobals();
});

function makeBase64Pcm(samples: number[]): string {
	const buf = new ArrayBuffer(samples.length * 2);
	const view = new Int16Array(buf);
	view.set(samples);
	const bytes = new Uint8Array(buf);
	let bin = '';
	for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
	return btoa(bin);
}

describe('PCMPlayer', () => {
	it('keeps cumulative item time across underruns without counting the silence gap', () => {
		const player = new PCMPlayer({ sampleRate: 8000 });
		const chunk = makeBase64Pcm(new Array(8000).fill(0));
		player.play(chunk, 'reply_1');
		lastContext.currentTime = 2;
		player.play(chunk, 'reply_1');
		lastContext.currentTime = 2.5;
		expect(player.stop()).toEqual([{ itemId: 'reply_1', playedMs: 1500 }]);
		player.play(chunk, 'reply_2');
		lastContext.currentTime = 2.75;
		expect(player.stop()).toEqual([{ itemId: 'reply_2', playedMs: 250 }]);
	});

	it('lazily creates an AudioContext on first play with the requested sample rate', () => {
		const player = new PCMPlayer({ sampleRate: 8000 });
		expect(contextsConstructed).toBe(0);

		player.play(makeBase64Pcm([0, 0]));

		expect(contextsConstructed).toBe(1);
		expect(lastContext.sampleRate).toBe(8000);
	});

	it('reuses the same context across consecutive play calls', () => {
		const player = new PCMPlayer({ sampleRate: 8000 });
		player.play(makeBase64Pcm([1, 2]));
		player.play(makeBase64Pcm([3, 4]));

		expect(contextsConstructed).toBe(1);
	});

	it('resumes a suspended context (e.g. backgrounded tab)', () => {
		const player = new PCMPlayer({ sampleRate: 8000 });
		player.play(makeBase64Pcm([0]));
		lastContext.state = 'suspended';

		player.play(makeBase64Pcm([0]));

		expect(lastContext.resume).toHaveBeenCalledTimes(1);
	});

	it('decodes Int16 → Float32 normalised by PCM16_MAX_VALUE', () => {
		const player = new PCMPlayer({ sampleRate: 8000 });
		player.play(makeBase64Pcm([0, 32767, -32768]));

		const copy = buffersCreated[0].copyToChannel as Mock;
		const float = copy.mock.calls[0][0] as Float32Array;
		expect(float[0]).toBeCloseTo(0);
		expect(float[1]).toBeCloseTo(32767 / 32768);
		expect(float[2]).toBeCloseTo(-1);
	});

	it('schedules consecutive chunks gaplessly via nextStartTime', () => {
		const player = new PCMPlayer({ sampleRate: 8000 });
		player.play(makeBase64Pcm(new Array(800).fill(0))); // 0.1s at 8kHz
		player.play(makeBase64Pcm(new Array(800).fill(0)));

		expect(sourcesCreated[0].start).toHaveBeenCalledWith(0);
		expect(sourcesCreated[1].start).toHaveBeenCalledWith(0.1);
	});

	it('stop halts every scheduled source and resets scheduling for the next chunk', () => {
		const player = new PCMPlayer({ sampleRate: 8000 });
		player.play(makeBase64Pcm(new Array(800).fill(0))); // scheduled at 0.0s
		player.play(makeBase64Pcm(new Array(800).fill(0))); // scheduled at 0.1s

		player.stop(); // barge-in

		expect(sourcesCreated[0].stop).toHaveBeenCalledTimes(1);
		expect(sourcesCreated[1].stop).toHaveBeenCalledTimes(1);

		player.play(makeBase64Pcm(new Array(800).fill(0)));
		expect(sourcesCreated[2].start).toHaveBeenCalledWith(0); // nextStartTime reset → schedule from currentTime
	});

	it('stop is safe before any playback', () => {
		const player = new PCMPlayer({ sampleRate: 8000 });
		expect(() => player.stop()).not.toThrow();
	});

	it('catches up to currentTime if it has drifted past nextStartTime', () => {
		const player = new PCMPlayer({ sampleRate: 8000 });
		player.play(makeBase64Pcm([0]));
		lastContext.currentTime = 5.0;

		player.play(makeBase64Pcm(new Array(800).fill(0)));

		expect(sourcesCreated[1].start).toHaveBeenCalledWith(5.0);
	});

	it('swallows decode errors and logs them', () => {
		const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
		const player = new PCMPlayer({ sampleRate: 8000 });

		expect(() => player.play('not valid base64 !@#$')).not.toThrow();
		expect(errSpy).toHaveBeenCalled();
	});

	it('clamps volume to [0, 1]', () => {
		const player = new PCMPlayer({ sampleRate: 8000 });
		player.play(makeBase64Pcm([0]));

		player.volume = 0.5;
		expect(lastGain.gain.value).toBe(0.5);

		player.volume = 2;
		expect(lastGain.gain.value).toBe(1);

		player.volume = -1;
		expect(lastGain.gain.value).toBe(0);
	});

	it('volume getter returns 1 before context is created', () => {
		const player = new PCMPlayer({ sampleRate: 8000 });
		expect(player.volume).toBe(1);
	});

	it('volume setter is a no-op before context is created', () => {
		const player = new PCMPlayer({ sampleRate: 8000 });
		expect(() => {
			player.volume = 0.3;
		}).not.toThrow();
	});

	it('destroy closes the context and resets scheduling', () => {
		const player = new PCMPlayer({ sampleRate: 8000 });
		player.play(makeBase64Pcm(new Array(800).fill(0)));
		const ctx = lastContext;

		player.destroy();
		expect(ctx.close).toHaveBeenCalledTimes(1);

		player.play(makeBase64Pcm(new Array(800).fill(0)));
		expect(contextsConstructed).toBe(2);
		expect(sourcesCreated[1].start).toHaveBeenCalledWith(0); // scheduling reset
	});

	it('destroy is safe to call before any playback', () => {
		const player = new PCMPlayer({ sampleRate: 8000 });
		expect(() => player.destroy()).not.toThrow();
	});
});

it('prepares a suspended context without scheduling audio or declaring playback', async () => {
	const player = new PCMPlayer({ sampleRate: 24000 });
	const started = vi.fn();
	player.onUtteranceStart = started;
	await player.prepare();
	lastContext.state = 'suspended';
	const pending = Promise.withResolvers<void>();
	lastContext.resume.mockReturnValue(pending.promise);
	let ready = false;
	const preparation = player.prepare().then(() => {
		ready = true;
	});
	await Promise.resolve();
	expect(ready).toBe(false);
	expect(sourcesCreated).toHaveLength(0);
	expect(started).not.toHaveBeenCalled();
	pending.resolve();
	await preparation;
	expect(ready).toBe(true);
	expect(contextsConstructed).toBe(1);
	player.destroy();
});

it.each(['drain', 'stop', 'destroy'])(
	'preserves or cancels all scheduled samples while resume is pending: %s',
	async (ending) => {
		const player = new PCMPlayer({ sampleRate: 8000 });
		await player.prepare();
		lastContext.state = 'suspended';
		const pending = Promise.withResolvers<void>();
		lastContext.resume.mockReturnValue(pending.promise);
		const ended = vi.fn();
		player.onUtteranceEnd = ended;
		player.play(makeBase64Pcm(new Array(800).fill(16384)), 'greeting');
		player.play(makeBase64Pcm(new Array(800).fill(-16384)), 'greeting');
		expect(buffersCreated.map((buffer) => [...buffer.copyToChannel.mock.calls[0][0]])).toEqual([
			new Array(800).fill(0.5),
			new Array(800).fill(-0.5)
		]);
		expect(sourcesCreated.map((source) => source.start.mock.calls[0][0])).toEqual([0, 0.1]);
		if (ending === 'stop') expect(player.stop()).toEqual([{ itemId: 'greeting', playedMs: 0 }]);
		if (ending === 'destroy') player.destroy();
		lastContext.state = 'running';
		pending.resolve();
		await pending.promise;
		lastContext.currentTime = 0.2;
		for (const source of sourcesCreated) source.onended?.();
		if (ending === 'drain') expect(ended).toHaveBeenCalledExactlyOnceWith([{ itemId: 'greeting', playedMs: 200 }]);
		else {
			expect(ended).not.toHaveBeenCalled();
			expect(sourcesCreated.every((source) => source.stop.mock.calls.length === 1)).toBe(true);
		}
	}
);
