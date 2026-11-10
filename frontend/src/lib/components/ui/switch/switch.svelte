<script lang="ts">
	import { Switch } from 'bits-ui';
	import { cn } from '#lib/utils/index.js';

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
</script>

<Switch.Root
	bind:checked
	{disabled}
	{id}
	{name}
	aria-label={ariaLabel}
	onCheckedChange={(v) => onchange?.(v)}
	class={cn(
		'group/switch focus-visible:ring-ring focus-visible:ring-offset-background relative inline-flex h-7 w-12 shrink-0 cursor-pointer items-center justify-center rounded-full focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50 pointer-coarse:h-11',
		className
	)}
>
	<span
		class="duration-fast bg-muted group-data-[state=checked]/switch:bg-primary pointer-events-none inline-flex h-7 w-12 shrink-0 items-center rounded-full border-2 border-transparent transition-colors"
	>
		<Switch.Thumb
			class={cn(
				'ease-spring duration-fast shadow-soft pointer-events-none block h-5.5 w-5.5 rounded-full bg-white ring-0 transition-transform',
				'data-[state=checked]:translate-x-5 data-[state=unchecked]:translate-x-0.5'
			)}
		/>
	</span>
</Switch.Root>
