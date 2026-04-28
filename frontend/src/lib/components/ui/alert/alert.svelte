<script lang="ts" module>
	import { tv, type VariantProps } from 'tailwind-variants';

	/** Inline notification surface (form errors, banners, hints). */
	export const alertVariants = tv({
		base: 'text-foreground/80 rounded-xl p-3 text-sm',
		variants: {
			variant: {
				info: 'bg-info-muted',
				success: 'bg-success-muted text-success',
				warning: 'bg-warning-muted',
				error: 'bg-error-muted text-error',
				neutral: 'bg-muted/50'
			}
		},
		defaultVariants: {
			variant: 'info'
		}
	});

	export type AlertVariant = VariantProps<typeof alertVariants>['variant'];
</script>

<script lang="ts">
	import { cn } from '$lib/utils';
	import type { Snippet } from 'svelte';
	import type { IconComponent } from '$lib/types';

	interface Props {
		class?: string;
		variant?: AlertVariant;
		/** Optional leading icon — rendered at `h-4 w-4` to match the text line. */
		icon?: IconComponent;
		children?: Snippet;
	}

	let { class: className, variant = 'info', icon: Icon, children }: Props = $props();

	// Icon color follows the variant's foreground — error/success use their own
	// text color, info/warning tint the icon to the semantic hue so the alert
	// reads at a glance even when the text is left at default foreground.
	const iconClass = $derived.by(() => {
		switch (variant) {
			case 'success':
				return 'text-success';
			case 'error':
				return 'text-error';
			case 'warning':
				return 'text-warning';
			case 'info':
				return 'text-info';
			default:
				return 'text-muted-foreground';
		}
	});
</script>

<div class={cn(alertVariants({ variant }), className)} role="alert">
	{#if Icon}
		<div class="flex items-center gap-2">
			<Icon class={cn('h-4 w-4 shrink-0', iconClass)} aria-hidden="true" />
			<div class="flex-1">{@render children?.()}</div>
		</div>
	{:else}
		{@render children?.()}
	{/if}
</div>
