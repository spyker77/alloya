import { vi } from 'vitest';
import type { WaveSurferOptions } from 'wavesurfer.js';

export class AudioPlayerFake {
	static instances: AudioPlayerFake[] = [];
	static create = vi.fn((options: WaveSurferOptions) => {
		const instance = new AudioPlayerFake(options);
		AudioPlayerFake.instances.push(instance);
		return instance;
	});
	listeners = new Map<string, ((value: number) => void)[]>();
	position = 0;
	duration = 65;
	playing = false;
	constructor(public options: WaveSurferOptions) {}
	on(name: string, callback: (value: number) => void) {
		this.listeners.set(name, [...(this.listeners.get(name) ?? []), callback]);
	}
	emit(name: string, value = 0) {
		for (const callback of this.listeners.get(name) ?? []) callback(value);
	}
	getDuration() {
		return this.duration;
	}
	getCurrentTime() {
		return this.position;
	}
	seekTo = vi.fn((fraction: number) => {
		this.position = fraction * this.duration;
		this.emit('seeking');
	});
	playPause = vi.fn(async () => {
		this.playing = !this.playing;
		this.emit(this.playing ? 'play' : 'pause');
	});
	setPlaybackRate = vi.fn();
	destroy = vi.fn(() => {
		this.playing = false;
		this.listeners.clear();
	});
}
