<script lang="ts" module>
	import { tv, type VariantProps } from 'tailwind-variants';

	export const alertVariants = tv({
		base: 'text-foreground/80 rounded-xl p-3 text-sm',
		variants: {
			variant: {
				info: 'bg-info-muted text-info-700',
				success: 'bg-success-muted text-success-700',
				warning: 'bg-warning-muted text-warning-700',
				error: 'bg-error-muted text-error-700',
				neutral: 'bg-muted text-foreground border-border border'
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
		icon?: IconComponent;
		id?: string;
		children?: Snippet;
	}

	let { class: className, variant = 'info', icon: Icon, id, children }: Props = $props();

	// Icon color follows the variant's foreground — error/success use their own
	// text color, info/warning tint the icon to the semantic hue so the alert
	// reads at a glance even when the text is left at default foreground.
	const iconClass = $derived.by(() => {
		switch (variant) {
			case 'success':
				return 'text-success-700';
			case 'error':
				return 'text-error-700';
			case 'warning':
				return 'text-warning-700';
			case 'info':
				return 'text-info-700';
			default:
				return 'text-muted-foreground';
		}
	});
</script>

<div {id} class={cn(alertVariants({ variant }), className)} role="alert">
	{#if Icon}
		<div class="flex w-full items-start gap-2">
			<Icon class={cn('mt-0.5 h-4 w-4 shrink-0', iconClass)} aria-hidden="true" />
			<div class="min-w-0 flex-1">{@render children?.()}</div>
		</div>
	{:else}
		{@render children?.()}
	{/if}
</div>
