import { PCM16_MAX_VALUE } from '$lib/constants';

export interface PCMPlayerOptions {
	/** Sample rate in Hz (e.g. 24000 for playground, 8000 for live call monitoring). */
	sampleRate: number;
}

/**
 * Plays base64-encoded PCM16 audio chunks through the Web Audio API.
 *
 * Used by both the playground (24 kHz) and live call monitoring (8 kHz).
 * AudioContext and GainNode are created lazily on first play() call so the
 * browser's user-gesture requirement for AudioContext is satisfied.
 *
 * Chunks are scheduled back-to-back using Web Audio's precise timing so there
 * are no overlaps (scratchy audio) or gaps (dropped words) between packets.
 */
export class PCMPlayer {
	private audioContext: AudioContext | null = null;
	private gainNode: GainNode | null = null;
	private readonly sampleRate: number;
	/** The AudioContext time at which the next chunk should start playing. */
	private nextStartTime = 0;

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

	/** Decode a base64-encoded PCM16 chunk and schedule it for gapless playback. */
	play(base64Audio: string): void {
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

			// Schedule this chunk right after the previous one ends.
			// If we've fallen behind (nextStartTime < currentTime), snap to now
			// so we don't try to play in the past.
			const now = ctx.currentTime;
			if (this.nextStartTime < now) {
				this.nextStartTime = now;
			}
			source.start(this.nextStartTime);
			this.nextStartTime += audioBuffer.duration;
		} catch (error) {
			console.error('PCMPlayer: failed to play audio chunk:', error);
		}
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
		this.nextStartTime = 0;
		if (this.audioContext) {
			this.audioContext.close();
			this.audioContext = null;
			this.gainNode = null;
		}
	}
}
