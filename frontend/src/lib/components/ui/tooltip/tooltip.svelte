<script lang="ts">
	import { Tooltip as TooltipPrimitive } from 'bits-ui';
	import type { Snippet } from 'svelte';

	interface Props {
		content: string;
		open?: boolean;
		disableCloseOnTriggerClick?: boolean;
		ignoreNonKeyboardFocus?: boolean;
		side?: 'top' | 'bottom' | 'left' | 'right';
		sideOffset?: number;
		delayDuration?: number;
		class?: string;
		children?: Snippet;
		trigger?: Snippet<[{ props: Record<string, unknown> }]>;
	}

	let {
		content,
		open = $bindable(false),
		disableCloseOnTriggerClick = false,
		ignoreNonKeyboardFocus = false,
		side = 'top',
		sideOffset = 6,
		delayDuration = 150,
		class: className,
		children,
		trigger
	}: Props = $props();
</script>

<TooltipPrimitive.Provider {delayDuration}>
	<TooltipPrimitive.Root bind:open {disableCloseOnTriggerClick} {ignoreNonKeyboardFocus}>
		{#if trigger}
			<TooltipPrimitive.Trigger>
				{#snippet child({ props })}
					{@render trigger({ props })}
				{/snippet}
			</TooltipPrimitive.Trigger>
		{:else}
			<TooltipPrimitive.Trigger class={className}>
				{@render children?.()}
			</TooltipPrimitive.Trigger>
		{/if}
		{#if content}
			<TooltipPrimitive.Portal>
				<TooltipPrimitive.Content
					{side}
					{sideOffset}
					collisionPadding={8}
					class="glass text-popover-foreground border-border shadow-soft-lg z-(--z-floating) rounded-sm border px-2 py-1 text-xs whitespace-nowrap"
				>
					{content}
				</TooltipPrimitive.Content>
			</TooltipPrimitive.Portal>
		{/if}
	</TooltipPrimitive.Root>
</TooltipPrimitive.Provider>
