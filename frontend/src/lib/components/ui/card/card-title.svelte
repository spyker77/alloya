<script lang="ts">
	import { cn } from '$lib/utils';

	let { class: className, children, ...restProps }: { class?: string; children?: import('svelte').Snippet } = $props();
</script>

<h3 class={cn('text-2xl leading-none font-semibold tracking-tight', className)} {...restProps}>
	{@render children?.()}
</h3>
