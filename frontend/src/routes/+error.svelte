<script lang="ts">
	import * as m from '$lib/i18n/messages-shared';
	import { page } from '$app/state';
	import { invalidateAll } from '$app/navigation';
	import { Button } from '$lib/components/ui/button';
	import VoiceOrb from '$lib/components/ui/voice-orb/VoiceOrb.svelte';

	let isRetrying = $state(false);

	async function retry() {
		isRetrying = true;
		await invalidateAll();
		isRetrying = false;
	}
</script>

<div class="bg-background relative flex min-h-dvh items-center justify-center overflow-hidden p-4">
	<VoiceOrb
		class="absolute inset-0 [mask-image:radial-gradient(ellipse_90%_85%_at_50%_50%,black_30%,transparent_92%)]"
	/>

	<div class="relative w-full max-w-md text-center">
		<div class="mb-6">
			<span class="text-muted-foreground/30 text-8xl font-bold">{page.status}</span>
		</div>

		<h1 class="text-foreground mb-4 text-2xl font-semibold">
			{#if page.status === 404}
				{m.errors_pagenotfound()}
			{:else if page.status === 500}
				{m.errors_servererror()}
			{:else if page.status === 403}
				{m.errors_accessdenied()}
			{:else}
				{m.errors_generic()}
			{/if}
		</h1>

		<!--
			Never render ``page.error?.message`` verbatim: upstream FastAPI/Starlette
			defaults ("Internal Error") are English and stack-trace leaks are a
			security hazard. Any user-facing error text must go through a localized
			description keyed by status code.
		-->
		<p class="text-muted-foreground mb-8">
			{#if page.status === 404}
				{m.errors_pagenotfounddesc()}
			{:else if page.status === 500}
				{m.errors_servererrordesc()}
			{:else if page.status === 403}
				{m.errors_accessdenieddesc()}
			{:else}
				{m.errors_unexpectederror()}
			{/if}
		</p>

		<div class="flex justify-center gap-4">
			<Button variant="outline" onclick={retry} disabled={isRetrying}>
				{m.common_retry()}
			</Button>
			<Button variant="outline" onclick={() => history.back()}>
				{m.common_goback()}
			</Button>
			<Button href="/">
				{m.common_home()}
			</Button>
		</div>
	</div>
</div>
