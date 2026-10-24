<script lang="ts">
	import { cn } from '#lib/utils/index.js';

	interface Props {
		class?: string;
		interactive?: boolean;
		children?: import('svelte').Snippet;
		[key: string]: unknown;
	}

	let { class: className, interactive = false, children, ...restProps }: Props = $props();
</script>

<div
	class={cn(
		'bg-card border-surface-border text-card-foreground shadow-soft-sm rounded-xl border',
		interactive && 'card-interactive cursor-pointer',
		className
	)}
	{...restProps}
>
	{@render children?.()}
</div>
