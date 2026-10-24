<script lang="ts">
	import { cn } from '#lib/utils/index.js';
	import type { HTMLLabelAttributes } from 'svelte/elements';

	type Props = HTMLLabelAttributes & {
		class?: string;
		children?: import('svelte').Snippet;
	};

	let { class: className, children, ...restProps }: Props = $props();
</script>

<label
	class={cn('text-sm leading-none font-medium peer-disabled:cursor-not-allowed peer-disabled:opacity-70', className)}
	{...restProps}
>
	{@render children?.()}
</label>
