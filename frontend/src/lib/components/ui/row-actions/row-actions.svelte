<script lang="ts">
	import { Button } from '#lib/components/ui/button/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { Tooltip } from '#lib/components/ui/tooltip/index.js';
	import { cn } from '#lib/utils/index.js';
	import type { IconComponent } from '#lib/types.js';

	export interface RowAction {
		label: string;
		feedback?: string;
		icon: IconComponent;
		onclick?: () => void;
		href?: string;
		kind?: 'default' | 'destructive';
		disabled?: boolean;
		busy?: boolean;
	}

	let { actions, class: className }: { actions: RowAction[]; class?: string } = $props();
</script>

<div class={cn('flex items-center justify-end gap-1 pointer-coarse:gap-2', className)}>
	{#each actions as action (action.label)}
		<Tooltip content={action.feedback ?? action.label}>
			{#snippet trigger({ props })}
				<Button
					{...props}
					variant="ghost"
					size="icon"
					href={action.href}
					class={cn(
						'h-9 w-9 pointer-coarse:h-11 pointer-coarse:w-11',
						action.kind === 'destructive' && 'text-muted-foreground hover:text-destructive hover:bg-destructive/10'
					)}
					disabled={action.disabled || action.busy}
					onclick={action.onclick}
					aria-label={action.feedback ?? action.label}
				>
					{#if action.busy}
						<Spinner size="sm" />
					{:else}
						<action.icon class="h-4 w-4" />
					{/if}
				</Button>
			{/snippet}
		</Tooltip>
	{/each}
</div>
