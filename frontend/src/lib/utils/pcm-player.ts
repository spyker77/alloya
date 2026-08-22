import { PCM16_MAX_VALUE } from '$lib/constants';

export interface PCMPlayerOptions {
	sampleRate: number;
}

export interface PlaybackPosition {
	itemId: string | null;
	playedMs: number;
}

export class PCMPlayer {
	private audioContext: AudioContext | null = null;
	private gainNode: GainNode | null = null;
	private readonly sampleRate: number;
	private nextStartTime = 0;
	private sources: AudioBufferSourceNode[] = [];
	private currentItemId: string | null = null;
	private utteranceStartTime = 0;

	onUtteranceEnd: ((position: PlaybackPosition) => void) | null = null;

	constructor(options: PCMPlayerOptions) {
		this.sampleRate = options.sampleRate;
	}

	private ensureContext(): { ctx: AudioContext; gain: GainNode } {
		if (!this.audioContext) {
			this.audioContext = new AudioContext({ sampleRate: this.sampleRate });
			this.gainNode = this.audioContext.createGain();
			this.gainNode.connect(this.audioContext.destination);
		}
		// Resume if the browser suspended the context (e.g. tab in background).
		if (this.audioContext.state === 'suspended') {
			this.audioContext.resume();
		}
		return { ctx: this.audioContext, gain: this.gainNode! };
	}

	play(base64Audio: string, itemId: string | null = null): void {
		try {
			const { ctx, gain } = this.ensureContext();

			// Decode base64 → bytes → Int16.
			const binaryString = atob(base64Audio);
			const bytes = new Uint8Array(binaryString.length);
			for (let i = 0; i < binaryString.length; i++) {
				bytes[i] = binaryString.charCodeAt(i);
			}
			const pcm16 = new Int16Array(bytes.buffer);

			// Convert Int16 → Float32 (Web Audio API standard).
			const float32 = new Float32Array(pcm16.length);
			for (let i = 0; i < pcm16.length; i++) {
				float32[i] = pcm16[i] / PCM16_MAX_VALUE;
			}

			// Create buffer and schedule for gapless playback.
			const audioBuffer = ctx.createBuffer(1, float32.length, this.sampleRate);
			audioBuffer.copyToChannel(float32, 0);

			const source = ctx.createBufferSource();
			source.buffer = audioBuffer;
			source.connect(gain);

			const now = ctx.currentTime;
			const idle = this.nextStartTime < now;
			if (idle) {
				this.nextStartTime = now;
			}
			if (idle || (itemId !== null && itemId !== this.currentItemId)) {
				this.currentItemId = itemId;
				this.utteranceStartTime = this.nextStartTime;
			}
			source.start(this.nextStartTime);
			this.nextStartTime += audioBuffer.duration;
			this.sources.push(source);
			source.onended = () => {
				this.sources = this.sources.filter((s) => s !== source);
				if (this.sources.length === 0 && this.audioContext && this.nextStartTime > 0) {
					this.onUtteranceEnd?.(this.position());
				}
			};
		} catch (error) {
			console.error('PCMPlayer: failed to play audio chunk:', error);
		}
	}

	// The playhead within the current utterance — how much the listener has actually heard.
	position(): PlaybackPosition {
		if (!this.audioContext || this.nextStartTime === 0) {
			return { itemId: this.currentItemId, playedMs: 0 };
		}
		const playhead = Math.min(this.audioContext.currentTime, this.nextStartTime);
		return {
			itemId: this.currentItemId,
			playedMs: Math.max(0, Math.round((playhead - this.utteranceStartTime) * 1000))
		};
	}

	// Seconds of audio still scheduled to play (0 when idle) — lets callers wait out the tail (e.g. the
	// spoken goodbye) before tearing the context down, instead of cutting it off.
	get remainingPlaybackSeconds(): number {
		if (!this.audioContext) return 0;
		return Math.max(0, this.nextStartTime - this.audioContext.currentTime);
	}

	// Barge-in: halt playback immediately and drop any audio still scheduled ahead.
	// Returns where the playhead actually was, so the halt can be reported upstream.
	stop(): PlaybackPosition {
		const position = this.position();
		for (const source of this.sources) {
			try {
				source.onended = null;
				source.stop();
			} catch {
				// already stopped or ended — nothing to do
			}
		}
		this.sources = [];
		this.nextStartTime = 0;
		this.currentItemId = null;
		return position;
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
		this.sources = [];
		this.nextStartTime = 0;
		this.currentItemId = null;
		if (this.audioContext) {
			this.audioContext.close();
			this.audioContext = null;
			this.gainNode = null;
		}
	}
}
