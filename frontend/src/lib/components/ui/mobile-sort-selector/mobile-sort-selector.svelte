<script lang="ts">
	import * as m from '#lib/i18n/messages-dashboard.js';
	import { cn } from '#lib/utils/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import type { SortDirection } from '#lib/utils/index.js';

	interface SortOption {
		column: string;
		direction: SortDirection;
		label: string;
	}

	interface Props {
		options: SortOption[];
		sortColumn: string | null;
		sortDirection: SortDirection;
		onSortChange: (column: string, direction: SortDirection) => void;
		sortByLabel?: string;
		class?: string;
	}

	let { options, sortColumn, sortDirection, onSortChange, sortByLabel, class: className }: Props = $props();
	const id = $props.id();

	function handleChange(val: string) {
		const [col, dir] = val.split('-');
		onSortChange(col, dir as SortDirection);
	}
</script>

<div class={cn('mb-3 flex items-center gap-2 md:hidden', className)}>
	<Label for={id} class="text-muted-foreground text-sm">{sortByLabel ?? m.calls_sortby()}:</Label>
	<Select
		{id}
		value={sortColumn
			? `${sortColumn}-${sortDirection}`
			: options[0]
				? `${options[0].column}-${options[0].direction}`
				: ''}
		onchange={handleChange}
		class="h-9 min-w-0 flex-1 px-2 pointer-coarse:h-11"
		options={options.map((o) => ({ value: `${o.column}-${o.direction}`, label: o.label }))}
	/>
</div>
