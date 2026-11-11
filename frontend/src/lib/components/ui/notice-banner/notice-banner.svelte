<script lang="ts">
	import type { Snippet } from 'svelte';
	import { X } from '@lucide/svelte';
	import { Alert, type AlertVariant } from '#lib/components/ui/alert/index.js';
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import type { IconComponent } from '#lib/types.js';

	interface Props {
		variant?: AlertVariant;
		icon: IconComponent;
		title: string;
		dismissLabel?: string;
		onDismiss?: () => void;
		children: Snippet;
		actions?: Snippet;
	}

	let { variant = 'info', icon, title, dismissLabel, onDismiss, children, actions }: Props = $props();
</script>

<Alert {variant} {icon} class="mb-4">
	<div class="flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-start sm:justify-between sm:gap-4">
		<div class="min-w-0 space-y-1 wrap-anywhere sm:flex-[1_1_16rem]">
			<p class="font-medium text-balance">{title}</p>
			<p class="text-sm text-pretty opacity-90">{@render children()}</p>
		</div>
		{#if actions || onDismiss}
			<ActionGroup layout="stack" class="w-fit justify-items-start">
				{@render actions?.()}
				{#if onDismiss}
					<button
						type="button"
						onclick={onDismiss}
						aria-label={dismissLabel}
						class="text-foreground/50 hover:text-foreground focus-visible:ring-ring inline-flex cursor-pointer items-center justify-center rounded-full p-1 focus-visible:ring-2 focus-visible:outline-none pointer-coarse:min-h-11 pointer-coarse:min-w-11"
					>
						<X class="h-4 w-4" aria-hidden="true" />
					</button>
				{/if}
			</ActionGroup>
		{/if}
	</div>
</Alert>
