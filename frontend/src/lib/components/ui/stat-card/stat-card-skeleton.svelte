<script lang="ts">
	import { cn } from '$lib/utils';
	import { Card, CardContent, CardHeader } from '$lib/components/ui/card';

	interface Props {
		class?: string;
	}

	let { class: className }: Props = $props();
</script>

<Card class={cn(className)}>
	<CardHeader class="flex flex-row items-center justify-between space-y-0 pb-2">
		<div class="skeleton-shimmer h-4 w-20 rounded-sm"></div>
		<div class="skeleton-shimmer h-4 w-4 rounded-sm"></div>
	</CardHeader>
	<CardContent>
		<div class="skeleton-shimmer mb-1 h-7 w-16 rounded-sm"></div>
		<div class="skeleton-shimmer h-4 w-24 rounded-sm"></div>
	</CardContent>
</Card>
