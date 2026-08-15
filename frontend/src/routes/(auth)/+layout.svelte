<script lang="ts">
	import { page } from '$app/state';
	import { Card } from '$lib/components/ui/card';
	import VoiceOrb from '$lib/components/ui/voice-orb/VoiceOrb.svelte';
	import { captureFirstTouch } from '$lib/utils/attribution';

	let { children } = $props();

	// Ads can deep-link straight to /register — capture first-touch here too, not only on marketing pages.
	$effect(() => {
		captureFirstTouch(page.url);
	});
</script>

<div class="bg-background relative flex min-h-dvh flex-col items-center justify-center overflow-hidden p-4">
	<VoiceOrb
		class="absolute inset-0 [mask-image:radial-gradient(ellipse_90%_85%_at_50%_50%,black_30%,transparent_92%)]"
	/>

	<Card class="glass-frosted border-border shadow-soft-lg w-full max-w-md border">
		{@render children()}
	</Card>
</div>
