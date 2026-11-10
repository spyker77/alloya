<script lang="ts">
	import { cn } from '#lib/utils/index.js';
	import { inputVariants, type InputVariantProps } from '#lib/components/ui/control-variants.js';
	import type { Snippet } from 'svelte';
	import type { HTMLInputAttributes } from 'svelte/elements';

	type Props = Omit<HTMLInputAttributes, 'value'> & {
		class?: string;
		value?: string | number | null;
		invalid?: boolean;
		shape?: InputVariantProps['shape'];
		leftAdornment?: Snippet;
		rightAdornment?: Snippet;
		wrapperClass?: string;
	};

	let {
		class: className,
		wrapperClass,
		value = $bindable(''),
		type = 'text',
		invalid = false,
		shape = 'pill',
		leftAdornment,
		rightAdornment,
		...restProps
	}: Props = $props();

	const hasAdornment = $derived(!!leftAdornment || !!rightAdornment);
	const shellClass = $derived(
		cn(inputVariants({ invalid, shape }), 'file:border-0 file:bg-transparent file:text-sm file:font-medium')
	);
</script>

{#if hasAdornment}
	<div class={cn('relative w-full text-base md:text-sm pointer-coarse:text-base', wrapperClass)}>
		<input
			{type}
			bind:value
			aria-invalid={invalid || undefined}
			class={cn(
				shellClass,
				'peer text-[length:inherit] leading-[inherit]',
				leftAdornment && 'pl-11',
				rightAdornment && 'pr-11',
				className
			)}
			{...restProps}
		/>
		{#if leftAdornment}
			<span
				class="peer-placeholder-shown:text-muted-foreground pointer-events-none absolute top-1/2 left-4 flex -translate-y-1/2 items-center peer-disabled:opacity-50"
			>
				{@render leftAdornment()}
			</span>
		{/if}
		{#if rightAdornment}
			<span class="absolute top-1/2 right-4 flex -translate-y-1/2 items-center peer-disabled:opacity-50">
				{@render rightAdornment()}
			</span>
		{/if}
	</div>
{:else}
	<input {type} bind:value aria-invalid={invalid || undefined} class={cn(shellClass, className)} {...restProps} />
{/if}
