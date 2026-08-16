<script lang="ts">
	import * as m from '$lib/i18n/messages-dashboard';
	import { AudioPlayer } from '$lib/components/ui/audio-player';
	import { Music, MicOff, AudioLines } from 'lucide-svelte';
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
		<div class="text-muted-foreground flex items-start gap-2 text-sm">
			<MicOff class="mt-0.5 h-4 w-4 shrink-0 opacity-70" aria-hidden="true" />
			<div>
				<p>{m.calls_details_recordingdisabled()}</p>
				<p class="mt-0.5 text-xs">{m.calls_details_recordingdisableddescription()}</p>
				{#if action}{@render action()}{/if}
			</div>
		</div>
	{:else}
		<div class="text-muted-foreground flex items-start gap-2 text-sm">
			<AudioLines class="mt-0.5 h-4 w-4 shrink-0 opacity-70" aria-hidden="true" />
			<div>
				<p>{m.calls_details_recordingmissing()}</p>
				<p class="mt-0.5 text-xs">{m.calls_details_recordingmissingdescription()}</p>
			</div>
		</div>
	{/if}
</div>
