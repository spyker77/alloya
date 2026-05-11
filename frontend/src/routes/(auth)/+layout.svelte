<script lang="ts">
	import { Card } from '$lib/components/ui/card';
	import VoiceOrb from '$lib/components/website/VoiceOrb.svelte';

	let { children } = $props();
</script>

<div class="bg-background relative flex min-h-dvh flex-col items-center justify-center overflow-hidden p-4">
	<VoiceOrb
		class="absolute inset-0 [mask-image:radial-gradient(ellipse_90%_85%_at_50%_50%,black_30%,transparent_92%)]"
	/>

	<Card class="glass-frosted border-border w-full max-w-md border shadow-xl">
		{@render children()}
	</Card>
</div>
