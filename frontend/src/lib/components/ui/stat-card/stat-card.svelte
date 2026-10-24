<script lang="ts">
	import { cn } from '#lib/utils/index.js';
	import { Card, CardContent, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import type { Snippet } from 'svelte';
	import type { IconComponent } from '#lib/types.js';
	import { STAT_CARD_TITLE_BOX } from './index';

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
	<CardHeader class="flex flex-row items-start justify-between space-y-0 pb-2">
		<CardTitle class={cn(STAT_CARD_TITLE_BOX, 'line-clamp-2 font-medium')}>{title}</CardTitle>
		<Icon class="text-muted-foreground mt-0.5 h-4 w-4 shrink-0" />
	</CardHeader>
	<CardContent>
		<div class="text-2xl font-bold tabular-nums">{@render value()}</div>
		{#if subtitle}
			{@render subtitle()}
		{/if}
	</CardContent>
</Card>
