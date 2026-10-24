<script lang="ts">
	import * as m from '#lib/i18n/messages-shared.js';
	import { cn } from '#lib/utils/index.js';
	import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '#lib/components/ui/table/index.js';

	interface Props {
		columns?: number;
		rows?: number;
		class?: string;
	}

	let { columns = 4, rows = 3, class: className }: Props = $props();
</script>

<div class={cn('overflow-x-auto', className)} role="status" aria-label={m.aria_loading()}>
	<Table>
		<TableHeader>
			<TableRow>
				{#each Array.from({ length: columns }) as _, i (i)}
					<TableHead><div class="skeleton-shimmer h-4 w-20 rounded-sm"></div></TableHead>
				{/each}
			</TableRow>
		</TableHeader>
		<TableBody>
			{#each Array.from({ length: rows }) as _, r (r)}
				<TableRow>
					{#each Array.from({ length: columns }) as _, c (c)}
						<TableCell><div class="skeleton-shimmer h-4 w-24 max-w-full rounded-sm"></div></TableCell>
					{/each}
				</TableRow>
			{/each}
		</TableBody>
	</Table>
</div>
