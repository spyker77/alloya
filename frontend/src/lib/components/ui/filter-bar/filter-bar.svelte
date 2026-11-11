<script lang="ts">
	import * as m from '#lib/i18n/messages-shared.js';
	import { cn } from '#lib/utils/index.js';
	import { Card, CardContent } from '#lib/components/ui/card/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import type { Snippet } from 'svelte';
	import { X } from '@lucide/svelte';

	interface Props {
		searchValue: string;
		searchPlaceholder?: string;
		searchLabel?: string;
		hasSelectedFilters?: boolean;
		pending?: boolean;
		onClear: () => void;
		onSearchInput?: () => void;
		class?: string;
		filters?: Snippet;
	}

	let {
		searchValue = $bindable(),
		searchPlaceholder,
		searchLabel,
		hasSelectedFilters = false,
		pending = false,
		onClear,
		onSearchInput,
		class: className,
		filters
	}: Props = $props();
	function clear(event: MouseEvent) {
		if (!hasSelectedFilters || event.detail === 0) document.getElementById('search')?.focus({ preventScroll: true });
		onClear();
	}
</script>

<Card class={cn(className)}>
	<CardContent class="pt-6">
		<div class="flex flex-col gap-4 sm:flex-row sm:flex-wrap sm:items-end">
			<div class="w-full sm:min-w-[200px] sm:flex-1">
				<div class="relative mb-2 flex items-center gap-2">
					<Label for="search" class="text-sm">{searchLabel ?? m.common_search()}</Label>
					{#if pending}<Spinner size="sm" />{/if}
					{#if hasSelectedFilters}
						<Button
							variant="link"
							size="sm"
							class="absolute right-0 bottom-0 h-5 px-0 text-xs pointer-coarse:items-end"
							onclick={clear}
						>
							{m.common_clearfilters()}
						</Button>
					{/if}
				</div>
				<Input
					id="search"
					type="text"
					placeholder={searchPlaceholder}
					bind:value={searchValue}
					oninput={onSearchInput}
					class={searchValue && !hasSelectedFilters ? 'pr-12' : 'pr-4'}
				>
					{#snippet rightAdornment()}
						{#if searchValue && !hasSelectedFilters}
							<Button
								variant="ghost"
								size="icon"
								class="text-muted-foreground -mr-3"
								aria-label={m.common_clearsearch()}
								title={m.common_clearsearch()}
								onclick={clear}
							>
								<X aria-hidden="true" />
							</Button>
						{/if}
					{/snippet}
				</Input>
			</div>
			{#if filters}
				<div class="flex flex-wrap items-end gap-4">
					{@render filters()}
				</div>
			{/if}
		</div>
	</CardContent>
</Card>
