<script lang="ts" module>
	export type ActionLayout = 'adaptive' | 'stack' | 'compact';
</script>

<script lang="ts">
	import type { Snippet } from 'svelte';
	import { cn } from '#lib/utils/index.js';

	interface Props {
		layout: ActionLayout;
		class?: string;
		children: Snippet;
	}

	let { layout, class: className, children }: Props = $props();
</script>

<div
	data-action-layout={layout}
	class={cn(
		'max-w-full min-w-0 gap-2 empty:hidden',
		layout === 'compact'
			? 'flex flex-wrap items-center'
			: 'grid w-full sm:flex sm:w-auto sm:flex-wrap [&>*]:min-h-max [&>*]:min-w-0 [&>*]:wrap-anywhere [&>*]:whitespace-normal',
		layout === 'adaptive' && 'grid-cols-[repeat(auto-fit,minmax(min(100%,10rem),1fr))]',
		className
	)}
>
	{@render children()}
</div>
