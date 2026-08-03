<script lang="ts">
	import { cn } from '$lib/utils';
	import { Card, CardContent, CardHeader, CardTitle } from '$lib/components/ui/card';
	import type { Snippet } from 'svelte';
	import type { IconComponent } from '$lib/types';

	interface Props {
		title: string;
		icon: IconComponent;
		class?: string;
		value: Snippet;
		subtitle?: Snippet;
	}

	let { title, icon: Icon, class: className, value, subtitle }: Props = $props();
</script>

<Card class={cn('stat-card', className)}>
	<CardHeader class="flex flex-row items-center justify-between space-y-0 pb-2">
		<CardTitle class="text-sm font-medium">{title}</CardTitle>
		<Icon class="text-muted-foreground h-4 w-4" />
	</CardHeader>
	<CardContent>
		<div class="text-2xl font-bold tabular-nums">{@render value()}</div>
		{#if subtitle}
			{@render subtitle()}
		{/if}
	</CardContent>
</Card>
