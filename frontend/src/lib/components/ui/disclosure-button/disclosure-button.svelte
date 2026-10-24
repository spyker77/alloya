<script lang="ts">
	import { ChevronDown } from '@lucide/svelte';
	import { cn } from '#lib/utils/index.js';

	interface Props {
		label: string;
		expanded: boolean;
		onclick: () => void;
		disabled?: boolean;
		controls?: string;
		variant?: 'default' | 'card';
		class?: string;
	}

	let { label, expanded, onclick, disabled = false, controls, variant = 'default', class: className }: Props = $props();
</script>

<button
	type="button"
	{disabled}
	class={cn(
		'focus-visible:ring-ring duration-fast flex min-h-9 w-full items-center justify-between gap-3 text-left font-semibold transition-colors focus-visible:ring-2 focus-visible:outline-none disabled:opacity-50 motion-reduce:transition-none pointer-coarse:min-h-11',
		variant === 'card'
			? 'bg-card border-surface-border text-card-foreground shadow-soft-sm hover:bg-muted/50 rounded-xl border p-6 text-2xl leading-none tracking-tight'
			: 'text-muted-foreground hover:text-foreground rounded-sm text-xs tracking-wide uppercase',
		variant === 'card' && expanded && 'bg-primary/5 ring-primary/20 ring-2',
		className
	)}
	{onclick}
	aria-expanded={expanded}
	aria-controls={controls}
>
	<span>{label}</span>
	<ChevronDown
		class="duration-fast shrink-0 transition-transform motion-reduce:transition-none {variant === 'card'
			? 'h-5 w-5'
			: 'h-4 w-4'} {expanded ? 'rotate-180' : ''}"
		strokeWidth={1.75}
	/>
</button>
