<script lang="ts">
	import { Select } from 'bits-ui';
	import { cn } from '#lib/utils/index.js';
	import { inputVariants } from '#lib/components/ui/control-variants.js';
	import { Check, ChevronDown } from '@lucide/svelte';

	interface SelectOption {
		value: string;
		label: string;
		disabled?: boolean;
	}

	interface Props {
		value?: string;
		options: SelectOption[];
		placeholder?: string;
		disabled?: boolean;
		id?: string;
		name?: string;
		required?: boolean;
		invalid?: boolean;
		'aria-describedby'?: string;
		class?: string;
		onchange?: (value: string) => void;
	}

	let {
		value = $bindable(''),
		options,
		placeholder = '',
		disabled = false,
		id,
		name,
		required = false,
		invalid = false,
		'aria-describedby': ariaDescribedby,
		class: className,
		onchange
	}: Props = $props();

	const selectedLabel = $derived(options.find((o) => o.value === value)?.label ?? '');

	function handleValueChange(v: string) {
		value = v;
		onchange?.(v);
	}
</script>

<Select.Root type="single" bind:value={() => value, handleValueChange} {disabled} {name} {required}>
	<Select.Trigger
		{id}
		aria-invalid={invalid || undefined}
		aria-describedby={ariaDescribedby}
		class={cn(inputVariants({ invalid }), 'text-foreground cursor-pointer items-center justify-between', className)}
	>
		<span class={cn('truncate', !selectedLabel && 'text-muted-foreground')}>
			{selectedLabel || placeholder}
		</span>
		<ChevronDown class="text-muted-foreground h-4 w-4 shrink-0" />
	</Select.Trigger>

	<Select.Portal>
		<Select.Content
			class="glass text-popover-foreground border-border shadow-soft-lg z-(--z-floating) max-h-60 w-[var(--bits-floating-anchor-width)] min-w-[8rem] overflow-auto rounded-lg border p-1"
			sideOffset={4}
		>
			{#each options as option (option.value)}
				<Select.Item
					value={option.value}
					label={option.label}
					disabled={option.disabled}
					class={cn(
						'relative flex w-full cursor-pointer items-center rounded-full py-1.5 pr-8 pl-2 text-sm outline-none select-none pointer-coarse:min-h-11',
						'data-[highlighted]:bg-muted data-[highlighted]:text-foreground',
						'data-[disabled]:pointer-events-none data-[disabled]:opacity-50'
					)}
				>
					<span class="min-w-0 wrap-anywhere">{option.label}</span>
					{#if option.value === value}
						<span class="absolute right-2 flex h-3.5 w-3.5 items-center justify-center">
							<Check class="h-4 w-4" />
						</span>
					{/if}
				</Select.Item>
			{/each}
		</Select.Content>
	</Select.Portal>
</Select.Root>
