<script lang="ts">
	import { onDestroy } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { Headphones } from '@lucide/svelte';
	import * as m from '#lib/i18n/messages-dashboard.js';
	import { Button, type ButtonSize, type ButtonVariant } from '#lib/components/ui/button/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { AudioListenStore } from '#lib/stores/audio-listen.svelte.js';

	let { callId, variant, size }: { callId: string; variant: ButtonVariant; size?: ButtonSize } = $props();
	const audio = new AudioListenStore();

	$effect(() => {
		if (audio.error) toast.error(audio.error, { id: `listen:${callId}` });
	});
	onDestroy(() => audio.disconnect());
</script>

<Button
	variant={audio.isListening ? 'default' : variant}
	{size}
	aria-busy={audio.status === 'connecting'}
	onclick={() => (audio.status === 'disconnected' ? audio.connect(callId) : audio.disconnect())}
>
	{#if audio.status === 'connecting'}
		<Spinner size="sm" />
	{:else}
		<Headphones class={audio.isListening ? 'animate-pulse' : ''} />
	{/if}
	{audio.status === 'disconnected' ? m.calls_details_listen() : m.calls_details_stoplistening()}
</Button>
