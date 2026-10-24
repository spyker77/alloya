<script lang="ts">
	import { cn } from '#lib/utils/index.js';

	let {
		class: className,
		level = 2,
		children,
		...restProps
	}: { class?: string; level?: 1 | 2 | 3; children?: import('svelte').Snippet } = $props();
</script>

<svelte:element
	this={`h${level}`}
	class={cn('text-2xl leading-none font-semibold tracking-tight', className)}
	{...restProps}
>
	{@render children?.()}
</svelte:element>
