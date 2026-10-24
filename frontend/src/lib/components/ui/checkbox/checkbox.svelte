<script lang="ts">
	import { Checkbox } from 'bits-ui';
	import { Check } from '@lucide/svelte';
	import { cn } from '#lib/utils/index.js';

	interface Props {
		checked?: boolean;
		disabled?: boolean;
		required?: boolean;
		id?: string;
		name?: string;
		'aria-label'?: string;
		'aria-labelledby'?: string;
		'aria-describedby'?: string;
		class?: string;
		onchange?: (checked: boolean) => void;
	}

	let {
		checked = $bindable(false),
		disabled = false,
		required = false,
		id,
		name,
		'aria-label': ariaLabel,
		'aria-labelledby': ariaLabelledby,
		'aria-describedby': ariaDescribedby,
		class: className,
		onchange
	}: Props = $props();

	function handleCheckedChange(value: boolean) {
		checked = value;
		onchange?.(value);
	}
</script>

<Checkbox.Root
	bind:checked
	{disabled}
	{required}
	{id}
	{name}
	aria-label={ariaLabel}
	aria-labelledby={ariaLabelledby}
	aria-describedby={ariaDescribedby}
	onCheckedChange={handleCheckedChange}
	class={cn(
		'border-control focus-visible:ring-ring focus-visible:ring-offset-background flex h-5 w-5 shrink-0 cursor-pointer items-center justify-center rounded-md border transition-colors focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50',
		'data-[state=checked]:border-primary data-[state=checked]:bg-primary data-[state=checked]:text-primary-foreground',
		className
	)}
>
	{#snippet children({ checked: isChecked })}
		{#if isChecked}
			<Check class="h-3.5 w-3.5" aria-hidden="true" />
		{/if}
	{/snippet}
</Checkbox.Root>
