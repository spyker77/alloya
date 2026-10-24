<script lang="ts">
	import { Card } from '#lib/components/ui/card/index.js';
	import VoiceOrb from '#lib/components/ui/voice-orb/VoiceOrb.svelte';
	import { auth } from '#lib/stores/auth.svelte.js';

	let { children } = $props();
</script>

<div
	class="bg-background relative flex min-h-dvh flex-col items-center justify-center overflow-hidden pt-[max(1rem,env(safe-area-inset-top))] pr-[max(1rem,env(safe-area-inset-right))] pb-[max(1rem,env(safe-area-inset-bottom))] pl-[max(1rem,env(safe-area-inset-left))]"
>
	<VoiceOrb
		class="absolute inset-0 [mask-image:radial-gradient(ellipse_90%_85%_at_50%_50%,black_30%,transparent_92%)]"
	/>

	<main id="main-content" class="w-full max-w-md">
		<Card class="glass-frosted border-border shadow-soft-lg w-full border">
			<fieldset disabled={auth.state.isLoading} class="min-w-0">
				{@render children()}
			</fieldset>
		</Card>
	</main>
</div>
