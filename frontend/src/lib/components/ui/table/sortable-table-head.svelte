<script lang="ts" generics="T extends string">
	import { cn } from '#lib/utils/index.js';
	import { ChevronUp, ChevronDown, ChevronsUpDown } from '@lucide/svelte';
	import type { SortDirection } from '#lib/utils/index.js';

	let {
		column,
		label,
		sortColumn,
		sortDirection,
		ontoggle,
		class: className,
		...restProps
	}: {
		column: T;
		label: string;
		sortColumn: T | null;
		sortDirection: SortDirection;
		ontoggle: (column: T) => void;
		class?: string;
	} = $props();

	const isActive = $derived(sortColumn === column);
</script>

<th
	aria-sort={isActive ? (sortDirection === 'asc' ? 'ascending' : 'descending') : 'none'}
	class={cn(
		'text-muted-foreground h-12 px-4 text-left align-middle font-medium [&:has([role=checkbox])]:pr-0',
		className
	)}
	{...restProps}
>
	<button
		type="button"
		onclick={() => ontoggle(column)}
		class="hover:text-foreground inline-flex cursor-pointer touch-manipulation items-center gap-1.5 font-medium transition-colors pointer-coarse:min-h-11 pointer-coarse:min-w-11"
		class:text-foreground={isActive}
		class:text-muted-foreground={!isActive}
	>
		{label}
		<span class="inline-flex flex-col">
			{#if isActive}
				{#if sortDirection === 'asc'}
					<ChevronUp class="h-4 w-4" />
				{:else}
					<ChevronDown class="h-4 w-4" />
				{/if}
			{:else}
				<ChevronsUpDown class="h-4 w-4 opacity-30" />
			{/if}
		</span>
	</button>
</th>
