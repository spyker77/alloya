<script lang="ts">
	import { Popover, Command } from 'bits-ui';
	import { cn } from '#lib/utils/index.js';
	import { inputVariants } from '#lib/components/ui/control-variants.js';
	import { Check, ChevronsUpDown, Search } from '@lucide/svelte';

	interface Option {
		value: string;
		label: string;
		keywords?: string[];
	}

	interface Props {
		value?: string;
		options: Option[];
		placeholder?: string;
		searchPlaceholder?: string;
		emptyText?: string;
		disabled?: boolean;
		id?: string;
		invalid?: boolean;
		'aria-describedby'?: string;
		class?: string;
		onchange?: (value: string) => void;
	}

	let {
		value = $bindable(''),
		options,
		placeholder = '',
		searchPlaceholder = '',
		emptyText = '',
		disabled = false,
		id,
		invalid = false,
		'aria-describedby': ariaDescribedby,
		class: className,
		onchange
	}: Props = $props();

	let open = $state(false);
	let search = $state('');

	const selectedLabel = $derived(options.find((o) => o.value === value)?.label ?? '');

	function choose(v: string) {
		value = v;
		onchange?.(v);
		open = false;
	}
</script>

<Popover.Root
	bind:open
	onOpenChange={(o) => {
		if (!o) search = '';
	}}
>
	<Popover.Trigger
		{id}
		{disabled}
		aria-haspopup="listbox"
		aria-expanded={open}
		aria-invalid={invalid || undefined}
		aria-describedby={ariaDescribedby}
		class={cn(inputVariants({ invalid }), 'text-foreground cursor-pointer items-center justify-between', className)}
	>
		<span class={cn('truncate', !selectedLabel && 'text-muted-foreground')}>
			{selectedLabel || placeholder}
		</span>
		<ChevronsUpDown class="text-muted-foreground h-4 w-4 shrink-0" />
	</Popover.Trigger>
	<Popover.Portal>
		<Popover.Content
			sideOffset={4}
			class="glass text-popover-foreground border-border shadow-soft-lg z-(--z-floating) w-[var(--bits-floating-anchor-width)] min-w-[12rem] overflow-hidden rounded-lg border p-0"
		>
			<Command.Root shouldFilter={true} loop={true}>
				<div class="border-border flex items-center gap-2 border-b px-3">
					<Search class="text-muted-foreground h-4 w-4 shrink-0" />
					<Command.Input
						bind:value={search}
						placeholder={searchPlaceholder}
						class="placeholder:text-muted-foreground flex h-10 w-full border-0 bg-transparent text-sm focus-visible:ring-0 focus-visible:outline-none pointer-coarse:h-11"
					/>
				</div>
				<Command.List class="max-h-60 overflow-y-auto p-1">
					<Command.Empty class="text-muted-foreground py-6 text-center text-sm">
						{emptyText}
					</Command.Empty>
					{#each options as opt (opt.value)}
						<Command.Item
							value={opt.label}
							keywords={opt.keywords}
							onSelect={() => choose(opt.value)}
							class="data-[selected]:bg-muted data-[selected]:text-foreground flex cursor-pointer items-center gap-2 rounded-full px-2 py-2 text-sm transition-colors pointer-coarse:min-h-11"
						>
							<Check class={cn('h-4 w-4 shrink-0', opt.value === value ? 'opacity-100' : 'opacity-0')} />
							<span class="truncate">{opt.label}</span>
						</Command.Item>
					{/each}
				</Command.List>
			</Command.Root>
		</Popover.Content>
	</Popover.Portal>
</Popover.Root>
