<script lang="ts">
	import { Slider } from 'bits-ui';
	import { cn } from '#lib/utils/index.js';

	interface Props {
		value?: number;
		min?: number;
		max?: number;
		step?: number;
		disabled?: boolean;
		id?: string;
		class?: string;
		ariaLabel?: string;
		formatValue?: (value: number) => string;
		onchange?: (value: number) => void;
	}

	let {
		value = $bindable(0),
		min = 0,
		max = 100,
		step = 1,
		disabled = false,
		id,
		class: className,
		ariaLabel,
		formatValue,
		onchange
	}: Props = $props();

	function handleValueChange(v: number) {
		value = v;
		onchange?.(v);
	}
</script>

<Slider.Root
	type="single"
	bind:value
	{min}
	{max}
	{step}
	{disabled}
	{id}
	onValueChange={handleValueChange}
	class={cn(
		'relative flex h-10 w-full min-w-0 touch-none items-center select-none pointer-coarse:h-11',
		disabled && 'opacity-50',
		className
	)}
>
	{#snippet children({ thumbs })}
		<span class="bg-muted relative h-2 w-full grow overflow-hidden rounded-full">
			<Slider.Range class="bg-primary absolute h-full" />
		</span>
		{#each thumbs as index (index)}
			<Slider.Thumb
				{index}
				aria-label={ariaLabel}
				aria-valuetext={formatValue?.(value) ?? String(value)}
				class="border-primary ring-offset-background focus-visible:ring-ring shadow-soft block h-5.5 w-5.5 rounded-full border-2 bg-white transition-colors focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:outline-none disabled:pointer-events-none"
			/>
		{/each}
	{/snippet}
</Slider.Root>
