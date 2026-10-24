import { beforeEach, describe, expect, it, vi } from 'vitest';

import { PCMPlayer } from '#lib/utils/pcm-player.js';

class FakeSourceNode {
	buffer: { duration: number } | null = null;
	onended: (() => void) | null = null;
	started = false;
	stopped = false;
	connect() {}
	start() {
		this.started = true;
	}
	stop() {
		this.stopped = true;
	}
}

class FakeAudioContext {
	currentTime = 0;
	state = 'running';
	destination = {};
	sources: FakeSourceNode[] = [];
	createGain() {
		return { connect: () => {}, gain: { value: 1 } };
	}
	createBuffer(_channels: number, length: number, sampleRate: number) {
		return { duration: length / sampleRate, copyToChannel: () => {} };
	}
	createBufferSource() {
		const source = new FakeSourceNode();
		this.sources.push(source);
		return source;
	}
	resume() {}
	close() {}
}

function chunk(samples: number): string {
	const bytes = new Uint8Array(samples * 2);
	let binary = '';
	for (const b of bytes) binary += String.fromCharCode(b);
	return btoa(binary);
}

let ctx: FakeAudioContext;

beforeEach(() => {
	ctx = new FakeAudioContext();
	vi.stubGlobal(
		'AudioContext',
		class {
			constructor() {
				return ctx;
			}
		}
	);
});

describe('PCMPlayer playback position', () => {
	it.each([
		{ time: 0.25, ended: false },
		{ time: 1.25, ended: false },
		{ time: 1.25, ended: true }
	])('stops both queued items at $time seconds with first ended=$ended', ({ time, ended }) => {
		const player = new PCMPlayer({ sampleRate: 24000 });
		player.play(chunk(24000), 'item_A');
		ctx.currentTime = 0.1;
		player.play(chunk(24000), 'item_B');
		ctx.currentTime = time;
		if (ended) ctx.sources[0].onended?.();
		expect(player.stop()).toEqual([
			{ itemId: 'item_A', playedMs: time < 1 ? 250 : 1000 },
			{ itemId: 'item_B', playedMs: time < 1 ? 0 : 250 }
		]);
		expect(ctx.sources.slice(ended ? 1 : 0).every((source) => source.stopped && source.onended === null)).toBe(true);
		expect(player.stop()).toEqual([]);
	});

	it('keeps cumulative item time around anonymous audio and a later underrun', () => {
		const player = new PCMPlayer({ sampleRate: 24000 });
		const ended = vi.fn();
		player.onUtteranceEnd = ended;
		player.play(chunk(24000), 'item_A');
		player.play(chunk(24000));
		player.play(chunk(24000), 'item_A');
		ctx.currentTime = 3;
		for (const source of ctx.sources) source.onended?.();
		expect(ended).toHaveBeenCalledTimes(1);
		expect(ended).toHaveBeenCalledWith([
			{ itemId: 'item_A', playedMs: 2000 },
			{ itemId: null, playedMs: 1000 }
		]);
		ctx.currentTime = 4;
		player.play(chunk(24000), 'item_A');
		ctx.currentTime = 4.25;
		expect(player.stop()).toEqual([{ itemId: 'item_A', playedMs: 2250 }]);
	});

	it('preserves the anonymous monitoring drain clock and cancels callbacks on disposal', () => {
		const player = new PCMPlayer({ sampleRate: 24000 });
		const ended = vi.fn();
		player.onUtteranceEnd = ended;
		player.play(chunk(24000));
		player.play(chunk(24000));
		ctx.currentTime = 0.25;
		expect(player.remainingPlaybackSeconds).toBe(1.75);
		const staleEnd = ctx.sources[0].onended;
		player.destroy();
		staleEnd?.();
		expect(ended).not.toHaveBeenCalled();
		expect(ctx.sources.every((source) => source.stopped && source.onended === null)).toBe(true);
		expect(player.remainingPlaybackSeconds).toBe(0);
	});

	it('returns the partial utterance receipt and freezes it on stop', () => {
		const player = new PCMPlayer({ sampleRate: 24000 });
		player.play(chunk(24000), 'item_A');
		player.play(chunk(24000), 'item_A');

		ctx.currentTime = 0.75;
		const halted = player.stop();
		ctx.currentTime = 1.75;
		expect(halted).toEqual([{ itemId: 'item_A', playedMs: 750 }]);
		expect(ctx.sources.every((s) => s.stopped)).toBe(true);
	});

	it('caps the previous item and reports the partial next item before delayed end callbacks', () => {
		const player = new PCMPlayer({ sampleRate: 24000 });
		player.play(chunk(12000), 'item_A');

		ctx.currentTime = 2.0;
		player.play(chunk(24000), 'item_B');
		ctx.currentTime = 2.25;
		expect(player.stop()).toEqual([
			{ itemId: 'item_A', playedMs: 500 },
			{ itemId: 'item_B', playedMs: 250 }
		]);
	});

	it('fires onUtteranceEnd with the final position when the queue drains naturally', () => {
		const player = new PCMPlayer({ sampleRate: 24000 });
		const ended = vi.fn();
		player.onUtteranceEnd = ended;
		player.play(chunk(24000), 'item_A');

		ctx.currentTime = 1.1;
		ctx.sources[0].onended?.();

		expect(ended).toHaveBeenCalledWith([{ itemId: 'item_A', playedMs: 1000 }]);
	});

	it('a stopped source never fires the drain callback', () => {
		const player = new PCMPlayer({ sampleRate: 24000 });
		const ended = vi.fn();
		player.onUtteranceEnd = ended;
		player.play(chunk(24000), 'item_A');

		player.stop();

		expect(ctx.sources[0].onended).toBeNull();
		expect(ended).not.toHaveBeenCalled();
	});
});
