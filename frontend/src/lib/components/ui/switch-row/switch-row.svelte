<script lang="ts">
	import type { Snippet } from 'svelte';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { cn } from '#lib/utils/index.js';

	let id = $props.id();

	interface Props {
		checked?: boolean;
		disabled?: boolean;
		title: string;
		description?: string;
		variant?: 'default' | 'compact';
		onchange?: (checked: boolean) => void;
		children?: Snippet;
	}

	let {
		checked = $bindable(false),
		disabled = false,
		title,
		description,
		variant = 'default',
		onchange,
		children
	}: Props = $props();
</script>

<div class={cn('flex items-center justify-between gap-4', variant === 'default' && 'py-4 first:pt-0 last:pb-0')}>
	<label for={id} class={cn('cursor-pointer', variant === 'default' && 'space-y-0.5')}>
		<p class={cn('font-medium', variant === 'default' ? 'text-sm' : 'text-sm')}>{title}</p>
		{#if description}
			<p class={cn('text-muted-foreground', variant === 'default' ? 'text-sm' : 'text-xs')}>
				{description}
			</p>
		{/if}
		{#if children}{@render children()}{/if}
	</label>
	<Switch {id} bind:checked {disabled} {onchange} aria-label={title} />
</div>
