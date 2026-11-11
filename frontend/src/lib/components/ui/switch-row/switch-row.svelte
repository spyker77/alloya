<script lang="ts">
	import type { Snippet } from 'svelte';
	import * as m from '#lib/i18n/messages-shared.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { cn } from '#lib/utils/index.js';

	let id = $props.id();

	interface Props {
		checked?: boolean;
		disabled?: boolean;
		loading?: boolean;
		title: string;
		description?: string;
		variant?: 'default' | 'compact';
		onchange?: (checked: boolean) => void;
		children?: Snippet;
	}

	let {
		checked = $bindable(false),
		disabled = false,
		loading = false,
		title,
		description,
		variant = 'default',
		onchange,
		children
	}: Props = $props();
</script>

<div class={cn('flex items-center justify-between gap-4', variant === 'default' && 'py-4 first:pt-0 last:pb-0')}>
	<label
		for={loading ? undefined : id}
		class={cn(!loading && 'cursor-pointer', variant === 'default' && 'space-y-0.5')}
	>
		<p class="text-sm font-medium">{title}</p>
		{#if description}
			<p class={cn('text-muted-foreground', variant === 'default' ? 'text-sm' : 'text-xs')}>
				{description}
			</p>
		{/if}
		{#if children}{@render children()}{/if}
	</label>
	{#if loading}
		<span class="flex h-7 w-12 shrink-0 items-center pointer-coarse:h-11" role="status" aria-label={m.aria_loading()}>
			<span class="skeleton-shimmer h-7 w-full rounded-full"></span>
		</span>
	{:else}
		<Switch {id} bind:checked {disabled} {onchange} aria-label={title} />
	{/if}
</div>
