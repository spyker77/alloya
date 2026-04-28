<script lang="ts">
	import { cn } from '$lib/utils';
	import type { HTMLTextareaAttributes } from 'svelte/elements';

	type Props = Omit<HTMLTextareaAttributes, 'value'> & {
		class?: string;
		value?: string;
		autoResize?: boolean;
	};

	let { class: className, value = $bindable(''), autoResize = false, ...restProps }: Props = $props();

	let el = $state<HTMLTextAreaElement | null>(null);

	$effect(() => {
		// Track value so effect re-runs when content changes
		void value;
		if (autoResize && el) {
			el.style.height = 'auto';
			el.style.height = el.scrollHeight + 'px';
		}
	});
</script>

<textarea
	bind:this={el}
	bind:value
	class={cn(
		'border-input bg-background ring-offset-background placeholder:text-muted-foreground focus-visible:ring-ring flex min-h-[100px] w-full touch-manipulation rounded-md border px-3 py-2.5 text-base focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50 md:text-sm',
		className
	)}
	{...restProps}
></textarea>
