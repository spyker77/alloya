<script lang="ts">
	import { ChevronDown } from '@lucide/svelte';
	import { cn } from '$lib/utils';

	interface Props {
		label: string;
		expanded: boolean;
		onclick: () => void;
		disabled?: boolean;
		class?: string;
	}

	let { label, expanded, onclick, disabled = false, class: className }: Props = $props();
</script>

<button
	type="button"
	{disabled}
	class={cn(
		'text-muted-foreground hover:text-foreground flex w-full items-center justify-between text-xs font-semibold tracking-wide uppercase transition-colors disabled:opacity-50',
		className
	)}
	{onclick}
	aria-expanded={expanded}
>
	<span>{label}</span>
	<ChevronDown class="h-4 w-4 transition-transform {expanded ? 'rotate-180' : ''}" strokeWidth={1.75} />
</button>
