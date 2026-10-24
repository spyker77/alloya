<script lang="ts" module>
	import { variants, type VariantProps } from '#lib/components/ui/variants.js';

	export const badgeVariants = variants({
		base: 'inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold transition-colors focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2',
		variants: {
			variant: {
				default: 'border-transparent bg-primary text-primary-foreground hover:bg-primary/80',
				secondary: 'border-transparent bg-secondary text-secondary-foreground hover:bg-secondary/80',
				outline: 'text-foreground',
				success: 'border-transparent bg-success-muted text-success-700',
				warning: 'border-transparent bg-warning-muted text-warning-700',
				error: 'border-transparent bg-error-muted text-error-700',
				destructive: 'border-transparent bg-destructive text-destructive-foreground hover:bg-destructive/80'
			}
		},
		defaultVariants: {
			variant: 'default'
		}
	});

	export type BadgeVariant = VariantProps<typeof badgeVariants>['variant'];
</script>

<script lang="ts">
	import { cn } from '#lib/utils/index.js';

	let {
		class: className,
		variant = 'default',
		children,
		...restProps
	}: { class?: string; variant?: BadgeVariant; children?: import('svelte').Snippet } = $props();
</script>

<div class={cn(badgeVariants({ variant }), className)} {...restProps}>
	{@render children?.()}
</div>
