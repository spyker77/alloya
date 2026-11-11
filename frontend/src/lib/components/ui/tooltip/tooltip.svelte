<script module lang="ts">
	import { MediaQuery } from 'svelte/reactivity';
	const hover = new MediaQuery('(any-hover: hover)');
</script>

<script lang="ts">
	import { Tooltip as TooltipPrimitive } from 'bits-ui';
	import type { Snippet } from 'svelte';

	interface Props {
		content: string | Snippet;
		open?: boolean;
		toggleOnTap?: boolean;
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
		toggleOnTap = false,
		ignoreNonKeyboardFocus = false,
		side = 'top',
		sideOffset = 6,
		delayDuration = 150,
		class: className,
		children,
		trigger
	}: Props = $props();
	let openAfterTap: boolean | null = null;
	const touchHandlers = {
		onpointerdowncapture(event: PointerEvent) {
			openAfterTap = event.pointerType === 'touch' ? !open : null;
		},
		onpointercancel() {
			openAfterTap = null;
		},
		onclickcapture() {
			if (openAfterTap !== null) open = openAfterTap;
			openAfterTap = null;
		}
	};
</script>

<TooltipPrimitive.Provider {delayDuration}>
	<TooltipPrimitive.Root bind:open disableCloseOnTriggerClick={toggleOnTap} {ignoreNonKeyboardFocus}>
		<TooltipPrimitive.Trigger>
			{#snippet child({ props })}
				{@const handlers = toggleOnTap
					? {
							...props,
							...touchHandlers,
							...(!hover.current && { onpointerenter: undefined, onpointermove: undefined })
						}
					: props}
				{#if trigger}
					{@render trigger({ props: handlers })}
				{:else}
					<button {...handlers} type="button" class={className}>{@render children?.()}</button>
				{/if}
			{/snippet}
		</TooltipPrimitive.Trigger>
		{#if content}
			<TooltipPrimitive.Portal>
				<TooltipPrimitive.Content
					role="tooltip"
					{side}
					{sideOffset}
					collisionPadding={8}
					class="glass text-popover-foreground border-border shadow-soft-lg z-(--z-floating) rounded-sm border px-2 py-1 text-xs whitespace-nowrap"
				>
					{#if typeof content === 'string'}{content}{:else}{@render content()}{/if}
				</TooltipPrimitive.Content>
			</TooltipPrimitive.Portal>
		{/if}
	</TooltipPrimitive.Root>
</TooltipPrimitive.Provider>
