<script lang="ts">
	import { Switch } from 'bits-ui';
	import { cn } from '$lib/utils';

	interface Props {
		checked?: boolean;
		disabled?: boolean;
		id?: string;
		name?: string;
		'aria-label'?: string;
		class?: string;
		onchange?: (checked: boolean) => void;
	}

	let {
		checked = $bindable(false),
		disabled = false,
		id,
		name,
		'aria-label': ariaLabel,
		class: className,
		onchange
	}: Props = $props();

	function handleCheckedChange(value: boolean) {
		checked = value;
		onchange?.(value);
	}
</script>

<Switch.Root
	bind:checked
	{disabled}
	{id}
	{name}
	aria-label={ariaLabel}
	onCheckedChange={handleCheckedChange}
	class={cn(
		'focus-visible:ring-ring focus-visible:ring-offset-background relative inline-flex h-7 w-12 shrink-0 cursor-pointer items-center rounded-full border-2 border-transparent transition-colors duration-200 focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50',
		'data-[state=checked]:bg-primary data-[state=unchecked]:bg-muted',
		className
	)}
>
	<Switch.Thumb
		class={cn(
			'ease-spring pointer-events-none block h-5.5 w-5.5 rounded-full bg-white shadow-lg ring-0 transition-transform duration-200',
			'data-[state=checked]:translate-x-5 data-[state=unchecked]:translate-x-0.5'
		)}
	/>
</Switch.Root>
