<script lang="ts">
	import { cn } from '#lib/utils/index.js';

	let { class: className, children, ...restProps }: { class?: string; children?: import('svelte').Snippet } = $props();
</script>

<p class={cn('text-muted-foreground text-sm', className)} {...restProps}>
	{@render children?.()}
</p>
