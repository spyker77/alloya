import { PCM16_MAX_VALUE } from '#lib/constants.js';

export interface PCMPlayerOptions {
	sampleRate: number;
}

export interface PlaybackPosition {
	itemId: string | null;
	playedMs: number;
}

interface ScheduledPlayback {
	itemId: string | null;
	startTime: number;
	samples: number;
	playedSamples: number;
}

export class PCMPlayer {
	private audioContext: AudioContext | null = null;
	private gainNode: GainNode | null = null;
	private readonly sampleRate: number;
	private nextStartTime = 0;
	private sources: AudioBufferSourceNode[] = [];
	private playbacks: ScheduledPlayback[] = [];

	onUtteranceEnd: ((positions: PlaybackPosition[]) => void) | null = null;
	onUtteranceStart: (() => void) | null = null;

	constructor(options: PCMPlayerOptions) {
		this.sampleRate = options.sampleRate;
	}

	private ensureContext(): { ctx: AudioContext; gain: GainNode } {
		if (!this.audioContext) {
			this.audioContext = new AudioContext({ sampleRate: this.sampleRate });
			this.gainNode = this.audioContext.createGain();
			this.gainNode.connect(this.audioContext.destination);
		}
		return { ctx: this.audioContext, gain: this.gainNode! };
	}

	async prepare(): Promise<void> {
		const { ctx } = this.ensureContext();
		if (ctx.state !== 'running') await ctx.resume();
	}

	play(base64Audio: string, itemId: string | null = null): void {
		try {
			const { ctx, gain } = this.ensureContext();
			if (ctx.state !== 'running') {
				void this.prepare().catch((error) => console.error('PCMPlayer: failed to resume audio:', error));
			}

			const binaryString = atob(base64Audio);
			const bytes = new Uint8Array(binaryString.length);
			for (let i = 0; i < binaryString.length; i++) {
				bytes[i] = binaryString.charCodeAt(i);
			}
			const pcm16 = new Int16Array(bytes.buffer);

			const float32 = new Float32Array(pcm16.length);
			for (let i = 0; i < pcm16.length; i++) {
				float32[i] = pcm16[i] / PCM16_MAX_VALUE;
			}

			const audioBuffer = ctx.createBuffer(1, float32.length, this.sampleRate);
			audioBuffer.copyToChannel(float32, 0);

			const source = ctx.createBufferSource();
			source.buffer = audioBuffer;
			source.connect(gain);

			const now = ctx.currentTime;
			const drained = this.sources.length === 0;
			const idle = this.nextStartTime <= now;
			let previous = this.playbacks.at(-1);
			if (drained) {
				this.playbacks =
					previous?.itemId === itemId && itemId !== null
						? [
								{
									itemId,
									startTime: now,
									samples: 0,
									playedSamples: this.playbacks.reduce(
										(total, playback) =>
											total + (playback.itemId === itemId ? playback.playedSamples + playback.samples : 0),
										0
									)
								}
							]
						: [];
				previous = this.playbacks.at(-1);
			}
			const startTime = Math.max(now, this.nextStartTime);
			source.start(startTime);
			if (previous && previous.itemId === itemId) {
				if (idle) {
					previous.playedSamples += previous.samples;
					previous.samples = 0;
					previous.startTime = startTime;
				}
				previous.samples += pcm16.length;
			} else {
				this.playbacks.push({ itemId, startTime, samples: pcm16.length, playedSamples: 0 });
			}
			this.nextStartTime = startTime + audioBuffer.duration;
			this.sources.push(source);
			source.onended = () => {
				if (!this.sources.includes(source)) return;
				this.sources = this.sources.filter((s) => s !== source);
				if (this.sources.length === 0 && this.audioContext && this.nextStartTime > 0) {
					this.onUtteranceEnd?.(this.positions());
				}
			};
			if (drained || idle) this.onUtteranceStart?.();
		} catch (error) {
			console.error('PCMPlayer: failed to play audio chunk:', error);
		}
	}

	private positions(): PlaybackPosition[] {
		const now = this.audioContext?.currentTime ?? 0;
		const items = new Map<string | null, { played: number; total: number }>();
		for (const playback of this.playbacks) {
			const item = items.get(playback.itemId) ?? { played: 0, total: 0 };
			item.played +=
				playback.playedSamples + Math.max(0, Math.min(playback.samples, (now - playback.startTime) * this.sampleRate));
			item.total += playback.playedSamples + playback.samples;
			items.set(playback.itemId, item);
		}
		return [...items].map(([itemId, item]) => ({
			itemId,
			playedMs: Math.min(
				Math.round((item.played * 1000) / this.sampleRate),
				Math.floor((item.total * 1000) / this.sampleRate)
			)
		}));
	}

	get remainingPlaybackSeconds(): number {
		if (!this.audioContext) return 0;
		return Math.max(0, this.nextStartTime - this.audioContext.currentTime);
	}

	stop(): PlaybackPosition[] {
		const positions = this.positions();
		for (const source of this.sources) {
			try {
				source.onended = null;
				source.stop();
			} catch {}
		}
		this.sources = [];
		this.nextStartTime = 0;
		this.playbacks = [];
		return positions;
	}

	set volume(value: number) {
		if (this.gainNode) {
			this.gainNode.gain.value = Math.max(0, Math.min(1, value));
		}
	}

	get volume(): number {
		return this.gainNode?.gain.value ?? 1;
	}

	destroy(): void {
		this.stop();
		if (this.audioContext) {
			this.audioContext.close();
			this.audioContext = null;
			this.gainNode = null;
		}
	}
}
