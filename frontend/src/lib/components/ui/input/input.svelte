<script lang="ts">
	import { cn } from '$lib/utils';
	import type { Snippet } from 'svelte';
	import type { HTMLInputAttributes } from 'svelte/elements';

	type Props = Omit<HTMLInputAttributes, 'value'> & {
		class?: string;
		value?: string | number | null;
		leftAdornment?: Snippet;
		rightAdornment?: Snippet;
		wrapperClass?: string;
	};

	let {
		class: className,
		wrapperClass,
		value = $bindable(''),
		type = 'text',
		leftAdornment,
		rightAdornment,
		...restProps
	}: Props = $props();

	const hasAdornment = $derived(!!leftAdornment || !!rightAdornment);

	const baseInputClass =
		'border-input bg-background ring-offset-background placeholder:text-muted-foreground flex h-11 w-full touch-manipulation rounded-md border px-3 py-2.5 text-base file:border-0 file:bg-transparent file:text-sm file:font-medium focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50 md:text-sm';
</script>

{#if hasAdornment}
	<div class={cn('relative w-full text-base md:text-sm', wrapperClass)}>
		<input
			{type}
			bind:value
			class={cn(
				baseInputClass,
				'focus-visible:ring-ring',
				'peer text-[length:inherit] leading-[inherit]',
				leftAdornment && 'pl-10',
				rightAdornment && 'pr-10',
				className
			)}
			{...restProps}
		/>
		{#if leftAdornment}
			<span
				class="peer-placeholder-shown:text-muted-foreground pointer-events-none absolute top-1/2 left-3 flex -translate-y-1/2 items-center peer-disabled:opacity-50"
			>
				{@render leftAdornment()}
			</span>
		{/if}
		{#if rightAdornment}
			<span class="absolute top-1/2 right-3 flex -translate-y-1/2 items-center peer-disabled:opacity-50">
				{@render rightAdornment()}
			</span>
		{/if}
	</div>
{:else}
	<input {type} bind:value class={cn(baseInputClass, 'focus-visible:ring-ring', className)} {...restProps} />
{/if}
