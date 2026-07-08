import { SvelteMap } from 'svelte/reactivity';
import { voiceSample } from '$lib/api/generated';
import type { VoiceType } from '$lib/constants';
import type { YandexAmpluaType } from '$lib/data/voice-amplua';
import { AmplitudeMeter } from '$lib/utils/amplitude-meter.svelte';

export const voiceKey = (voice: string, amplua: string, text?: string): string => `${voice}:${amplua}:${text ?? ''}`;

export class VoicePreview {
	playingKey = $state<string | null>(null);
	loadingKey = $state<string | null>(null);
	errorKey = $state<string | null>(null);

	readonly #meter = new AmplitudeMeter();
	#ctx: AudioContext | null = null;
	#source: AudioBufferSourceNode | null = null;
	#playToken = 0; // bumped on every stop()/play() so a superseded in-flight request aborts
	#bufferCache = new SvelteMap<string, AudioBuffer>();

	get amplitude(): number {
		return this.#meter.amplitude;
	}

	async toggle(voice: VoiceType, amplua: YandexAmpluaType, text?: string): Promise<void> {
		if (this.playingKey === voiceKey(voice, amplua, text)) {
			this.stop();
			return;
		}
		await this.play(voice, amplua, text);
	}

	async play(voice: VoiceType, amplua: YandexAmpluaType, text?: string): Promise<void> {
		this.stop();
		const token = this.#playToken; // any later stop()/play() bumps this and aborts us mid-flight
		const key = voiceKey(voice, amplua, text);
		this.errorKey = null;
		this.loadingKey = key;
		try {
			const ctx = this.#ensureCtx();
			await ctx.resume();
			if (token !== this.#playToken) return;
			const audioBuffer = await this.#loadBuffer(key, voice, amplua, text, ctx);
			if (token !== this.#playToken) return; // a newer voice was clicked while we decoded

			const source = ctx.createBufferSource();
			source.buffer = audioBuffer;
			source.connect(this.#meter.analyser(ctx));
			source.onended = () => this.#onEnded(key);
			source.start();
			this.#source = source;
			this.playingKey = key;
			this.#meter.start();
		} catch {
			if (token === this.#playToken) this.errorKey = key;
		} finally {
			if (token === this.#playToken) this.loadingKey = null;
		}
	}

	stop(): void {
		this.#playToken++;
		this.#meter.stop();
		if (this.#source) {
			this.#source.onended = null;
			this.#source.stop();
			this.#source.disconnect();
			this.#source = null;
		}
		this.playingKey = null;
		this.loadingKey = null;
	}

	destroy(): void {
		this.stop();
		this.#meter.destroy();
		void this.#ctx?.close();
		this.#ctx = null;
		this.#bufferCache.clear();
	}

	async #loadBuffer(
		key: string,
		voice: VoiceType,
		amplua: YandexAmpluaType,
		text: string | undefined,
		ctx: AudioContext
	): Promise<AudioBuffer> {
		const cached = this.#bufferCache.get(key);
		if (cached) return cached;
		const blob = (await voiceSample({
			path: { voice, amplua },
			query: text ? { text } : undefined,
			throwOnError: true
		})) as Blob;
		const buffer = await ctx.decodeAudioData(await blob.arrayBuffer());
		this.#bufferCache.set(key, buffer);
		return buffer;
	}

	#ensureCtx(): AudioContext {
		this.#ctx ??= new AudioContext();
		return this.#ctx;
	}

	#onEnded(key: string): void {
		if (this.playingKey === key) this.stop();
	}
}
