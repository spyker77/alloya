<script lang="ts">
	import type { Snippet } from 'svelte';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import { cn } from '#lib/utils/index.js';

	const generatedId = $props.id();

	interface Props {
		id?: string;
		checked?: boolean;
		disabled?: boolean;
		required?: boolean;
		variant?: 'default' | 'compact';
		onchange?: (checked: boolean) => void;
		children: Snippet;
	}

	let {
		id = generatedId,
		checked = $bindable(false),
		disabled = false,
		required = false,
		variant = 'default',
		onchange,
		children
	}: Props = $props();
</script>

<label
	for={id}
	class={cn(
		'flex items-start',
		disabled ? 'cursor-not-allowed opacity-50' : 'cursor-pointer',
		variant === 'default'
			? 'border-border hover:bg-muted/30 gap-3 rounded-xl border p-3 transition-colors'
			: 'gap-2.5 pointer-coarse:min-h-11 pointer-coarse:py-3'
	)}
>
	<Checkbox {id} bind:checked {disabled} {required} {onchange} />
	<span class={cn(variant === 'default' ? 'text-foreground text-sm' : 'text-muted-foreground text-xs leading-relaxed')}>
		{@render children()}
	</span>
</label>
