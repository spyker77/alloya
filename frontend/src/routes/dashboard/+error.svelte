<script lang="ts">
	import * as m from '$lib/i18n/messages-shared';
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

<div class="flex min-h-[60vh] items-center justify-center p-4">
	<div class="w-full max-w-md text-center">
		<div class="mb-6">
			<span class="text-muted-foreground text-7xl font-bold">{page.status}</span>
		</div>

		<h1 class="text-foreground mb-4 text-xl font-semibold">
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

		<p class="text-muted-foreground mb-6 text-sm">
			{#if page.error?.message}
				{page.error.message}
			{:else if page.status === 404}
				{m.errors_pagenotfounddesc()}
			{:else if page.status === 500}
				{m.errors_servererrordesc()}
			{:else if page.status === 403}
				{m.errors_accessdenieddesc()}
			{:else}
				{m.errors_unexpectederror()}
			{/if}
		</p>

		<div class="flex justify-center gap-3">
			<Button variant="outline" size="sm" onclick={retry} disabled={isRetrying}>
				{m.common_retry()}
			</Button>
			<Button variant="outline" size="sm" onclick={() => history.back()}>
				{m.common_goback()}
			</Button>
			<Button size="sm" href="/dashboard">
				{m.nav_dashboard()}
			</Button>
		</div>
	</div>
</div>
