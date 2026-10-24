<script lang="ts">
	import { cn } from '#lib/utils/index.js';

	let { class: className, children, ...restProps }: { class?: string; children?: import('svelte').Snippet } = $props();

	const base = 'p-6 [&:not(:first-child)]:pt-0';
</script>

<div class={cn(base, className)} {...restProps}>
	{@render children?.()}
</div>
