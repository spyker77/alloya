<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { AudioPlayer } from '$lib/components/ui/audio-player';
	import { Music } from 'lucide-svelte';

	interface Props {
		/** Call ID — the player fetches the recording via ``getCallRecording``. */
		callId?: string;
		peaks?: number[] | null;
		recordingDuration?: number | null;
		currentTime?: number;
		isLoaded?: boolean;
		audioDuration?: number;
		audioUrl?: string;
		class?: string;
	}

	let {
		callId,
		peaks = null,
		recordingDuration = null,
		currentTime = $bindable(0),
		isLoaded = $bindable(false),
		audioDuration = $bindable(0),
		audioUrl,
		class: className
	}: Props = $props();

	let playerRef: ReturnType<typeof AudioPlayer> | null = $state(null);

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
</div>
