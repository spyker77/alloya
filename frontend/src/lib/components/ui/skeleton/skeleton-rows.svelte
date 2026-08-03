<script lang="ts">
	import * as m from '$lib/i18n/messages-shared';
	import { cn } from '$lib/utils';
	import { Card, CardContent } from '$lib/components/ui/card';

	interface Props {
		rows?: number;
		class?: string;
	}

	let { rows = 3, class: className }: Props = $props();
</script>

<div class={cn('grid gap-3', className)} role="status" aria-label={m.aria_loading()}>
	{#each Array.from({ length: rows }) as _, i (i)}
		<Card>
			<CardContent class="p-4">
				<div class="flex items-start justify-between gap-3">
					<div class="min-w-0 flex-1 space-y-2">
						<div class="skeleton-shimmer h-5 w-40 max-w-full rounded-sm"></div>
						<div class="skeleton-shimmer h-4 w-28 max-w-full rounded-sm"></div>
					</div>
					<div class="skeleton-shimmer h-6 w-20 shrink-0 rounded-full"></div>
				</div>
			</CardContent>
		</Card>
	{/each}
</div>
