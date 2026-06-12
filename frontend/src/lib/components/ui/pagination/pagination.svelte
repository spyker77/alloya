<script lang="ts">
	import * as m from '$lib/i18n/messages-shared';
	import { Button } from '$lib/components/ui/button';
	import { ChevronsLeft, ChevronLeft, ChevronRight, ChevronsRight } from 'lucide-svelte';

	interface Props {
		currentPage: number;
		totalPages: number;
		totalItems: number;
		pageSize: number;
		isLoading?: boolean;
		onchange: (page: number) => void;
	}

	let { currentPage, totalPages, totalItems, pageSize, isLoading = false, onchange }: Props = $props();

	const hasNextPage = $derived(currentPage < totalPages);
	const hasPrevPage = $derived(currentPage > 1);
	const from = $derived((currentPage - 1) * pageSize + 1);
	const to = $derived(Math.min(currentPage * pageSize, totalItems));

	function goToPage(page: number) {
		if (page < 1 || page > totalPages) return;
		onchange(page);
	}
</script>

{#if totalItems > 0}
	<div class="flex items-center justify-between">
		<p class="text-muted-foreground text-sm">
			{m.pagination_showing({ from, to, total: totalItems })}
		</p>
		{#if totalPages > 1}
			<div class="flex items-center gap-2">
				<!-- First Page -->
				<Button
					variant="outline"
					size="sm"
					onclick={() => goToPage(1)}
					disabled={!hasPrevPage || isLoading}
					aria-label={m.pagination_firstpage()}
				>
					<ChevronsLeft class="h-4 w-4" />
				</Button>

				<!-- Previous Page -->
				<Button
					variant="outline"
					size="sm"
					onclick={() => goToPage(currentPage - 1)}
					disabled={!hasPrevPage || isLoading}
					aria-label={m.pagination_previouspage()}
				>
					<ChevronLeft class="h-4 w-4" />
				</Button>

				<!-- Page Info -->
				<span class="px-2 text-sm">
					{m.pagination_page({ current: currentPage, total: totalPages })}
				</span>

				<!-- Next Page -->
				<Button
					variant="outline"
					size="sm"
					onclick={() => goToPage(currentPage + 1)}
					disabled={!hasNextPage || isLoading}
					aria-label={m.pagination_nextpage()}
				>
					<ChevronRight class="h-4 w-4" />
				</Button>

				<!-- Last Page -->
				<Button
					variant="outline"
					size="sm"
					onclick={() => goToPage(totalPages)}
					disabled={!hasNextPage || isLoading}
					aria-label={m.pagination_lastpage()}
				>
					<ChevronsRight class="h-4 w-4" />
				</Button>
			</div>
		{/if}
	</div>
{/if}
