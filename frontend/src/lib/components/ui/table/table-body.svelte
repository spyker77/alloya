<script lang="ts">
	import { cn } from '#lib/utils/index.js';

	let { class: className, children, ...restProps }: { class?: string; children?: import('svelte').Snippet } = $props();
</script>

<tbody class={cn('[&_tr:last-child]:border-0', className)} {...restProps}>
	{@render children?.()}
</tbody>
