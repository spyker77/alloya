<script lang="ts" module>
	import { variants, type VariantProps } from '#lib/components/ui/variants.js';
	import type { HTMLAnchorAttributes, HTMLButtonAttributes } from 'svelte/elements';

	export const buttonVariants = variants({
		base: 'inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-full text-sm font-medium ring-offset-background transition-colors duration-fast focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:pointer-events-none disabled:opacity-50 [&_svg]:pointer-events-none [&_svg]:size-4 [&_svg]:shrink-0 cursor-pointer touch-manipulation select-none',
		variants: {
			variant: {
				default: 'btn-default bg-primary text-primary-foreground border border-primary shadow-button',
				destructive: 'btn-destructive bg-destructive text-destructive-foreground border border-destructive',
				outline: 'btn-outline border border-input bg-background text-foreground',
				secondary: 'btn-secondary bg-secondary text-secondary-foreground border border-input',
				ghost: 'btn-ghost bg-transparent text-foreground',
				link: 'text-primary underline-offset-4 hover:underline'
			},
			size: {
				default: 'h-11 px-5 py-2.5 wrapping-action:h-auto wrapping-action:min-h-11',
				sm: 'h-10 px-4 pointer-coarse:h-11 wrapping-action:h-auto wrapping-action:min-h-10 wrapping-action:py-1 pointer-coarse:wrapping-action:h-auto pointer-coarse:wrapping-action:min-h-11',
				lg: 'h-12 px-7 wrapping-action:h-auto wrapping-action:min-h-12 wrapping-action:py-2',
				icon: 'h-11 w-11'
			}
		},
		defaultVariants: {
			variant: 'default',
			size: 'default'
		}
	});

	export type ButtonVariant = VariantProps<typeof buttonVariants>['variant'];
	export type ButtonSize = VariantProps<typeof buttonVariants>['size'];

	export interface ButtonProps extends HTMLButtonAttributes {
		variant?: ButtonVariant;
		size?: ButtonSize;
		href?: string;
		target?: HTMLAnchorAttributes['target'];
		rel?: string;
		loading?: boolean;
		class?: string;
		children?: import('svelte').Snippet;
	}
</script>

<script lang="ts">
	import { cn } from '#lib/utils/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';

	let {
		class: className,
		variant = 'default',
		size = 'default',
		disabled = false,
		loading = false,
		type = 'button',
		href,
		target,
		rel,
		children,
		...restProps
	}: ButtonProps = $props();
</script>

{#if href}
	<a
		{href}
		{target}
		{rel}
		aria-busy={loading || undefined}
		class={cn(buttonVariants({ variant, size }), (disabled || loading) && 'pointer-events-none opacity-50', className)}
		{...restProps as HTMLAnchorAttributes}
	>
		{#if loading}<Spinner size="sm" />{/if}
		{@render children?.()}
	</a>
{:else}
	<button
		{type}
		disabled={disabled || loading}
		aria-busy={loading || undefined}
		class={cn(buttonVariants({ variant, size }), className)}
		{...restProps}
	>
		{#if loading}<Spinner size="sm" />{/if}
		{@render children?.()}
	</button>
{/if}

<style>
	:global(.btn-default:hover:not(:disabled)) {
		background-color: var(--color-primary-hover);
	}

	:global(.btn-destructive:hover:not(:disabled)) {
		background-color: var(--color-destructive-hover);
	}

	:global(.btn-secondary:hover:not(:disabled)) {
		background-color: var(--color-secondary-hover);
	}

	:global(.btn-outline:not(.text-destructive):hover:not(:disabled)),
	:global(.btn-ghost:not(.text-destructive):hover:not(:disabled)) {
		background-color: color-mix(in srgb, var(--color-foreground) 6%, transparent);
	}

	:global(.btn-default:active:not(:disabled)) {
		background-color: var(--color-primary);
		opacity: 0.9;
		transform: scale(0.98) translateY(1px);
	}

	:global(.btn-destructive:active:not(:disabled)) {
		background-color: var(--color-destructive);
		opacity: 0.9;
		transform: scale(0.98) translateY(1px);
	}

	:global(.btn-outline:active:not(:disabled)),
	:global(.btn-ghost:active:not(:disabled)) {
		background-color: color-mix(in srgb, var(--color-foreground) 10%, transparent);
		transform: scale(0.98) translateY(1px);
	}

	:global(.btn-secondary:active:not(:disabled)) {
		background-color: var(--color-muted);
		transform: scale(0.98) translateY(1px);
	}
</style>
