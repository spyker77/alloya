<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { page } from '$app/state';
	import { invalidateAll } from '$app/navigation';
	import { Button } from '$lib/components/ui/button';
	let isRetrying = $state(false);

	async function retry() {
		isRetrying = true;
		await invalidateAll();
		isRetrying = false;
	}
</script>

<div class="bg-background relative flex min-h-dvh items-center justify-center overflow-hidden p-4">
	<!-- Animated gradient mesh (matches auth layout) -->
	<div class="pointer-events-none absolute inset-0" aria-hidden="true">
		<div
			class="animate-pulse-glow bg-primary/20 dark:bg-primary/30 absolute top-1/4 left-1/4 h-[500px] w-[500px] -translate-x-1/2 -translate-y-1/2 rounded-full blur-3xl"
		></div>
		<div
			class="animate-pulse-glow bg-accent/15 dark:bg-accent/20 absolute right-1/4 bottom-1/4 h-[400px] w-[400px] translate-x-1/2 translate-y-1/2 rounded-full blur-3xl [animation-direction:reverse] [animation-duration:5s]"
		></div>
		<div
			class="bg-primary/10 dark:bg-primary/15 absolute top-1/2 left-1/2 h-[300px] w-[600px] -translate-x-1/2 -translate-y-1/2 rounded-full blur-3xl"
		></div>
	</div>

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
