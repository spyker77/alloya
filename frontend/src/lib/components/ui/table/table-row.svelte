<script lang="ts">
	import { cn } from '#lib/utils/index.js';
	import type { Snippet } from 'svelte';
	import type { HTMLAttributes } from 'svelte/elements';

	let {
		class: className,
		children,
		...restProps
	}: HTMLAttributes<HTMLTableRowElement> & {
		class?: string;
		children?: Snippet;
	} = $props();
</script>

<tr class={cn('hover:bg-muted/50 data-[state=selected]:bg-muted border-b transition-colors', className)} {...restProps}>
	{@render children?.()}
</tr>
