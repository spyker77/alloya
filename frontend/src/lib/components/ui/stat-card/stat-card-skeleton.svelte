<script lang="ts">
	import { cn } from '#lib/utils/index.js';
	import { Card, CardContent, CardHeader } from '#lib/components/ui/card/index.js';
	import { STAT_CARD_TITLE_BOX } from './index';

	interface Props {
		class?: string;
	}

	let { class: className }: Props = $props();
</script>

<Card class={cn(className)}>
	<CardHeader class="flex flex-row items-start justify-between space-y-0 pb-2">
		<div class={cn(STAT_CARD_TITLE_BOX, 'flex-1')}>
			<div class="skeleton-shimmer h-4 w-20 rounded-sm"></div>
		</div>
		<div class="skeleton-shimmer mt-0.5 h-4 w-4 shrink-0 rounded-full"></div>
	</CardHeader>
	<CardContent>
		<div class="skeleton-shimmer mb-1 h-7 w-16 rounded-sm"></div>
		<div class="skeleton-shimmer h-4 w-24 rounded-sm"></div>
	</CardContent>
</Card>
