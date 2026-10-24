<script lang="ts">
	import { cn } from '#lib/utils/index.js';
	import type { HTMLTableAttributes } from 'svelte/elements';

	let {
		class: className,
		children,
		...restProps
	}: HTMLTableAttributes & { children?: import('svelte').Snippet } = $props();
</script>

<div class="relative w-full overflow-auto">
	<table class={cn('w-full caption-bottom text-sm', className)} {...restProps}>
		{@render children?.()}
	</table>
</div>
