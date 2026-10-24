<script lang="ts">
	import * as m from '#lib/i18n/messages-dashboard.js';
	import { AudioPlayer } from '#lib/components/ui/audio-player/index.js';
	import { Music } from '@lucide/svelte';
	import { recordingState } from './state';
	import type { Snippet } from 'svelte';

	interface Props {
		callId?: string;
		peaks?: number[] | null;
		recordingDuration?: number | null;
		recordingEnabled?: boolean;
		currentTime?: number;
		isLoaded?: boolean;
		audioDuration?: number;
		audioUrl?: string;
		action?: Snippet;
		class?: string;
	}

	let {
		callId,
		peaks = null,
		recordingDuration = null,
		recordingEnabled = true,
		currentTime = $bindable(0),
		isLoaded = $bindable(false),
		audioDuration = $bindable(0),
		audioUrl,
		action,
		class: className
	}: Props = $props();

	let playerRef: ReturnType<typeof AudioPlayer> | null = $state(null);

	const mode = $derived(recordingState(recordingDuration, recordingEnabled));

	export function seekTo(seconds: number) {
		playerRef?.seekTo(seconds);
	}

	export function playPause() {
		playerRef?.playPause();
	}
</script>

<div class={className}>
	<div class="mb-3 flex items-center gap-2">
		<Music class="text-muted-foreground h-4 w-4" aria-hidden="true" />
		<span class="text-muted-foreground text-sm font-medium">{m.calls_details_recording()}</span>
	</div>
	{#if mode === 'player'}
		<AudioPlayer
			bind:this={playerRef}
			bind:currentTime
			bind:isLoaded
			bind:audioDuration
			{callId}
			{peaks}
			{recordingDuration}
			{audioUrl}
		/>
	{:else if mode === 'disabled'}
		<p class="text-muted-foreground text-sm">{m.calls_details_recordingdisabled()}</p>
		{#if action}{@render action()}{/if}
	{:else}
		<p class="text-muted-foreground text-sm">{m.calls_details_recordingmissing()}</p>
	{/if}
</div>
