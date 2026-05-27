<script lang="ts">
	import type { Snippet } from 'svelte';
	import { Switch } from '$lib/components/ui/switch';
	import { cn } from '$lib/utils';

	let id = $props.id();

	interface Props {
		checked?: boolean;
		disabled?: boolean;
		title: string;
		description?: string;
		// 'default': `py-4 first:pt-0 last:pb-0` for divide-y groups.
		// 'compact': zero padding for `space-y-N` groups with smaller text.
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
