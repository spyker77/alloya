<script lang="ts">
	import { cn } from '#lib/utils/index.js';

	let { class: className, children, ...restProps }: { class?: string; children?: import('svelte').Snippet } = $props();
</script>

<th
	class={cn(
		'text-muted-foreground h-12 px-4 text-left align-middle font-medium [&:has([role=checkbox])]:pr-0',
		className
	)}
	{...restProps}
>
	{@render children?.()}
</th>
