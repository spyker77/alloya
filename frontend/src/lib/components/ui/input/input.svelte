<script lang="ts">
	import { cn } from '$lib/utils';
	import type { HTMLInputAttributes } from 'svelte/elements';

	// Allow numeric bindings so `type="number"` callers can bind a `number | null`
	// directly. Svelte's runtime coerces `<input type="number">` values to numbers
	// on input events, so the bindable type matches whatever the caller passes.
	type Props = Omit<HTMLInputAttributes, 'value'> & {
		class?: string;
		value?: string | number | null;
	};

	let { class: className, value = $bindable(''), type = 'text', ...restProps }: Props = $props();
</script>

<input
	{type}
	bind:value
	class={cn(
		'border-input bg-background ring-offset-background placeholder:text-muted-foreground focus-visible:ring-ring flex h-11 w-full touch-manipulation rounded-md border px-3 py-2.5 text-base file:border-0 file:bg-transparent file:text-sm file:font-medium focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50 md:text-sm',
		className
	)}
	{...restProps}
/>
