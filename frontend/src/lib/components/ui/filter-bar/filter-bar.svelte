<script lang="ts">
	import * as m from '#lib/i18n/messages-shared.js';
	import { cn } from '#lib/utils/index.js';
	import { Card, CardContent } from '#lib/components/ui/card/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import type { Snippet } from 'svelte';

	interface Props {
		searchValue: string;
		searchPlaceholder?: string;
		searchLabel?: string;
		hasActiveFilters: boolean;
		clearLabel?: string;
		onClear: () => void;
		onSearchInput?: () => void;
		class?: string;
		filters?: Snippet;
	}

	let {
		searchValue = $bindable(),
		searchPlaceholder,
		searchLabel,
		hasActiveFilters,
		clearLabel,
		onClear,
		onSearchInput,
		class: className,
		filters
	}: Props = $props();
</script>

<Card class={cn(className)}>
	<CardContent class="pt-6">
		<div class="flex flex-col gap-4 sm:flex-row sm:flex-wrap sm:items-end">
			<div class="w-full sm:min-w-[200px] sm:flex-1">
				<Label for="search" class="mb-2 block text-sm">{searchLabel ?? m.common_search()}</Label>
				<Input
					id="search"
					type="text"
					placeholder={searchPlaceholder}
					bind:value={searchValue}
					oninput={onSearchInput}
				/>
			</div>
			{#if filters}
				<div class="flex flex-wrap items-end gap-4">
					{@render filters()}
				</div>
			{/if}
			{#if hasActiveFilters}
				<Button variant="ghost" onclick={onClear}>{clearLabel ?? m.common_clearfilters()}</Button>
			{/if}
		</div>
	</CardContent>
</Card>
