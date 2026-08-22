import { beforeEach, describe, expect, it, vi } from 'vitest';

import { PCMPlayer } from '$lib/utils/pcm-player';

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
	it('reports the playhead within the current utterance and freezes it on stop', () => {
		const player = new PCMPlayer({ sampleRate: 24000 });
		player.play(chunk(24000), 'item_A'); // 1s scheduled at t=0
		player.play(chunk(24000), 'item_A'); // second 1s chunk, gapless

		ctx.currentTime = 0.75;
		expect(player.position()).toEqual({ itemId: 'item_A', playedMs: 750 });

		const halted = player.stop();
		expect(halted).toEqual({ itemId: 'item_A', playedMs: 750 });
		expect(ctx.sources.every((s) => s.stopped)).toBe(true);
	});

	it('caps the playhead at the scheduled end and starts a fresh utterance per item', () => {
		const player = new PCMPlayer({ sampleRate: 24000 });
		player.play(chunk(12000), 'item_A'); // 0.5s

		ctx.currentTime = 2.0; // long past the scheduled audio
		expect(player.position().playedMs).toBe(500);

		player.play(chunk(24000), 'item_B'); // idle restart → new utterance at t=2.0
		ctx.currentTime = 2.25;
		expect(player.position()).toEqual({ itemId: 'item_B', playedMs: 250 });
	});

	it('fires onUtteranceEnd with the final position when the queue drains naturally', () => {
		const player = new PCMPlayer({ sampleRate: 24000 });
		const ended = vi.fn();
		player.onUtteranceEnd = ended;
		player.play(chunk(24000), 'item_A');

		ctx.currentTime = 1.1;
		ctx.sources[0].onended?.();

		expect(ended).toHaveBeenCalledWith({ itemId: 'item_A', playedMs: 1000 });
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
