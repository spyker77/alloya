<script lang="ts">
	import * as m from '#lib/i18n/messages-shared.js';
	import { cn } from '#lib/utils/index.js';
	import { Card, CardContent } from '#lib/components/ui/card/index.js';

	interface Props {
		rows?: number;
		flat?: boolean;
		class?: string;
	}

	let { rows = 3, flat = false, class: className }: Props = $props();
</script>

{#snippet line()}
	<div class="flex items-start gap-3">
		{#if flat}
			<div class="skeleton-shimmer h-9 w-9 shrink-0 rounded-full"></div>
		{/if}
		<div class="min-w-0 flex-1 space-y-2">
			<div class="skeleton-shimmer h-5 w-40 max-w-full rounded-sm"></div>
			<div class="skeleton-shimmer h-4 w-28 max-w-full rounded-sm"></div>
		</div>
		<div class="skeleton-shimmer h-6 w-20 shrink-0 rounded-full"></div>
	</div>
{/snippet}

{#if flat}
	<div class={cn('bg-muted/20 divide-y rounded-xl', className)} role="status" aria-label={m.aria_loading()}>
		{#each Array.from({ length: rows }) as _, i (i)}
			<div class="p-4">{@render line()}</div>
		{/each}
	</div>
{:else}
	<div class={cn('grid gap-3', className)} role="status" aria-label={m.aria_loading()}>
		{#each Array.from({ length: rows }) as _, i (i)}
			<Card>
				<CardContent class="p-4">{@render line()}</CardContent>
			</Card>
		{/each}
	</div>
{/if}
