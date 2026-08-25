<script lang="ts">
	import * as m from '$lib/i18n/messages-dashboard';
	import { onMount, tick } from 'svelte';
	import { Button } from '$lib/components/ui/button';
	import { getCallRecording } from '$lib/api/generated';
	import { AUDIO_SKIP_SECONDS } from '$lib/constants';
	import { CircleAlert, Rewind, FastForward, Play, Pause } from 'lucide-svelte';

	interface Props {
		callId?: string;
		peaks?: number[] | null;
		recordingDuration?: number | null;
		currentTime?: number;
		isLoaded?: boolean;
		audioDuration?: number;
		audioUrl?: string;
	}

	let {
		callId,
		peaks = null,
		recordingDuration = null,
		currentTime = $bindable(0),
		isLoaded = $bindable(false),
		audioDuration = $bindable(0),
		audioUrl
	}: Props = $props();

	let containerRef: HTMLDivElement | null = $state(null);
	let wavesurfer: import('wavesurfer.js').default | null = $state(null);
	let isLoading = $state(false);
	let isPlaying = $state(false);
	let duration = $derived(audioDuration > 0 ? audioDuration : recordingDuration || 0);
	let error = $state('');

	// Playback speed
	const SPEED_OPTIONS = [0.5, 1, 1.5, 2] as const;
	let playbackRate = $state(1);

	const hasPeaks = $derived(peaks && peaks.length > 0 && recordingDuration && recordingDuration > 0);

	function formatTime(seconds: number): string {
		const mins = Math.floor(seconds / 60);
		const secs = Math.floor(seconds % 60);
		return `${mins}:${secs.toString().padStart(2, '0')}`;
	}

	function getThemeColors() {
		const style = getComputedStyle(document.documentElement);
		return {
			primary: style.getPropertyValue('--color-primary').trim(),
			muted: style.getPropertyValue('--color-muted-foreground').trim()
		};
	}

	function cycleSpeed() {
		const currentIndex = SPEED_OPTIONS.indexOf(playbackRate as (typeof SPEED_OPTIONS)[number]);
		const nextIndex = (currentIndex + 1) % SPEED_OPTIONS.length;
		playbackRate = SPEED_OPTIONS[nextIndex];
		if (wavesurfer) {
			wavesurfer.setPlaybackRate(playbackRate);
		}
	}

	function skipBack() {
		if (!wavesurfer) return;
		const d = wavesurfer.getDuration() || 1;
		wavesurfer.seekTo(Math.max(0, currentTime - AUDIO_SKIP_SECONDS) / d);
	}

	function skipForward() {
		if (!wavesurfer) return;
		const d = wavesurfer.getDuration() || 1;
		wavesurfer.seekTo(Math.min(d, currentTime + AUDIO_SKIP_SECONDS) / d);
	}

	export function seekTo(seconds: number) {
		if (!wavesurfer || !isLoaded) return;
		const d = wavesurfer.getDuration() || 1;
		wavesurfer.seekTo(Math.max(0, Math.min(seconds, d)) / d);
	}

	export function playPause() {
		if (!wavesurfer || !isLoaded) return;
		try {
			wavesurfer.playPause();
		} catch {
			// Ignore synchronous errors (e.g. from browser autoplay policy).
		}
	}

	function handleKeydown(e: KeyboardEvent) {
		if (!isLoaded) return;

		switch (e.key) {
			case ' ':
				e.preventDefault();
				wavesurfer?.playPause();
				break;
			case 'ArrowLeft':
				e.preventDefault();
				skipBack();
				break;
			case 'ArrowRight':
				e.preventDefault();
				skipForward();
				break;
		}
	}

	async function loadAudio() {
		if (isLoading || isLoaded) return;

		isLoading = true;
		error = '';

		// Clean up any previous failed WaveSurfer instance before retrying.
		if (wavesurfer) {
			wavesurfer.destroy();
			wavesurfer = null;
		}

		try {
			await tick();
			if (!containerRef) throw new Error('No container');

			let resolvedUrl: string;
			if (audioUrl) {
				resolvedUrl = audioUrl;
			} else {
				if (!callId) throw new Error('Either audioUrl or callId must be provided');
				const { url } = await getCallRecording({ path: { call_id: callId }, throwOnError: true });
				resolvedUrl = url;
			}

			const WaveSurfer = (await import('wavesurfer.js')).default;
			const { primary, muted } = getThemeColors();
			const media = new Audio();
			media.preload = 'auto';
			media.src = resolvedUrl;

			const options: Parameters<typeof WaveSurfer.create>[0] = {
				container: containerRef,
				media,
				waveColor: muted,
				progressColor: primary,
				cursorColor: primary,
				cursorWidth: 2,
				barWidth: 3,
				barGap: 2,
				barRadius: 3,
				height: 64,
				normalize: true
			};

			if (hasPeaks) {
				options.peaks = [peaks!];
				options.duration = recordingDuration!;
			}

			const ws = WaveSurfer.create(options);
			wavesurfer = ws;

			ws.on('ready', () => {
				isLoading = false;
				isLoaded = true;
				audioDuration = ws.getDuration();
			});
			ws.on('decode', () => {
				audioDuration = ws.getDuration();
			});
			ws.on('audioprocess', (t: number) => {
				// audioprocess fires every audio frame; ~7fps is plenty for the time display + transcript/mood
				// sync, and avoids storming the reactive graph (activeMessageIndex → mood + highlight) per frame.
				if (Math.abs(t - currentTime) >= 0.15) {
					currentTime = t;
				}
				// Re-sync on first tick: in some browsers getDuration() settles
				// to its final value only after playback starts.
				const d = ws.getDuration();
				if (d > 0 && d !== audioDuration) {
					audioDuration = d;
				}
			});
			ws.on('seeking', () => (currentTime = ws.getCurrentTime()));
			ws.on('play', () => (isPlaying = true));
			ws.on('pause', () => (isPlaying = false));
			ws.on('finish', () => {
				isPlaying = false;
				currentTime = duration;
			});
			ws.on('error', () => {
				// Only treat as a fatal error if audio hasn't loaded yet (actual load failure).
				// Post-load errors (e.g. NotAllowedError from autoplay) are non-fatal.
				if (!isLoaded) {
					error = m.audioplayer_loaderror();
					isLoading = false;
				}
			});
		} catch {
			error = m.audioplayer_loaderror();
			isLoading = false;
		}
	}

	// Auto-load when peaks arrive (covers both initial mount and late arrival)
	$effect(() => {
		if (hasPeaks && !isLoaded && !isLoading && !error) {
			loadAudio();
		}
	});

	onMount(() => {
		return () => {
			wavesurfer?.destroy();
		};
	});
</script>

<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
<!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
<div
	class="bg-muted/30 rounded-lg p-4"
	role="application"
	aria-label={m.audioplayer_playerlabel()}
	tabindex="0"
	onkeydown={handleKeydown}
>
	{#if error}
		<div class="flex flex-col items-center justify-center gap-3 py-6">
			<CircleAlert class="text-error-700 h-8 w-8" />
			<p class="text-error-700 text-sm">{error}</p>
			<Button variant="outline" size="sm" onclick={loadAudio}>{m.audioplayer_retry()}</Button>
		</div>
	{:else}
		<div class="space-y-3">
			<!-- Waveform container / placeholder -->
			{#if isLoaded || isLoading || hasPeaks}
				<div bind:this={containerRef} class="min-h-16 rounded-lg"></div>
			{:else}
				<button
					type="button"
					onclick={loadAudio}
					class="flex min-h-16 w-full cursor-pointer items-center justify-center rounded-lg transition-colors hover:bg-current/5"
					aria-label={m.audioplayer_loadaudio()}
				>
					<div class="bg-muted-foreground/25 flex h-0.5 w-full items-center justify-center rounded-full">
						<span class="text-muted-foreground bg-muted/30 rounded-full px-3 py-0.5 text-xs"
							>{m.audioplayer_clicktoload()}</span
						>
					</div>
				</button>
			{/if}

			<div class="flex items-center gap-2 sm:gap-3">
				<!-- Skip back -->
				<button
					type="button"
					onclick={skipBack}
					disabled={!isLoaded}
					class="text-muted-foreground hover:text-foreground flex h-10 w-10 cursor-pointer items-center justify-center rounded-full transition-colors disabled:pointer-events-none disabled:opacity-40 sm:h-9 sm:w-9"
					aria-label={m.audioplayer_skipback()}
				>
					<Rewind class="h-5 w-5" />
				</button>

				<!-- Play/Pause (also triggers load if not yet loaded) -->
				<button
					type="button"
					onclick={isLoaded ? () => wavesurfer?.playPause() : loadAudio}
					disabled={isLoading}
					class="bg-primary text-primary-foreground hover:bg-primary/90 flex h-11 w-11 cursor-pointer items-center justify-center rounded-full transition-colors disabled:opacity-50 sm:h-10 sm:w-10"
					aria-label={isPlaying ? m.audioplayer_pause() : m.audioplayer_play()}
				>
					{#if isLoading}
						<div class="h-5 w-5 animate-spin rounded-full border-2 border-current border-t-transparent"></div>
					{:else if isPlaying}
						<Pause class="h-5 w-5" fill="currentColor" />
					{:else}
						<Play class="ml-0.5 h-5 w-5" fill="currentColor" />
					{/if}
				</button>

				<!-- Skip forward -->
				<button
					type="button"
					onclick={skipForward}
					disabled={!isLoaded}
					class="text-muted-foreground hover:text-foreground flex h-10 w-10 cursor-pointer items-center justify-center rounded-full transition-colors disabled:pointer-events-none disabled:opacity-40 sm:h-9 sm:w-9"
					aria-label={m.audioplayer_skipforward()}
				>
					<FastForward class="h-5 w-5" />
				</button>

				<!-- Right-side controls -->
				<div class="ml-auto flex items-center gap-2 sm:gap-3">
					<!-- Playback speed -->
					<button
						type="button"
						onclick={cycleSpeed}
						disabled={!isLoaded}
						class="flex h-8 min-w-[3rem] cursor-pointer items-center justify-center rounded-md px-1.5 font-mono text-xs font-medium tabular-nums transition-colors disabled:pointer-events-none disabled:opacity-40 {playbackRate !==
						1
							? 'bg-primary/10 text-primary'
							: 'text-muted-foreground hover:text-foreground hover:bg-muted'}"
						aria-label={m.audioplayer_playbackspeed()}
					>
						{playbackRate}×
					</button>

					<!-- Time display -->
					<div class="text-muted-foreground font-mono text-sm tabular-nums">
						<span class="text-foreground">{formatTime(currentTime)}</span>
						<span class="mx-0.5">/</span>
						<span>{formatTime(duration)}</span>
					</div>
				</div>
			</div>
		</div>
	{/if}
</div>
