<script lang="ts">
	import { page } from '$app/state';
	import { Card } from '$lib/components/ui/card';
	import VoiceOrb from '$lib/components/ui/voice-orb/VoiceOrb.svelte';
	import { captureFirstTouch } from '$lib/utils/attribution';

	let { children } = $props();

	$effect(() => {
		captureFirstTouch(page.url);
	});
</script>

<div class="bg-background relative flex min-h-dvh flex-col items-center justify-center overflow-hidden p-4">
	<VoiceOrb
		class="absolute inset-0 [mask-image:radial-gradient(ellipse_90%_85%_at_50%_50%,black_30%,transparent_92%)]"
	/>

	<main id="main-content" class="w-full max-w-md">
		<Card class="glass-frosted border-border shadow-soft-lg w-full border">
			{@render children()}
		</Card>
	</main>
</div>
