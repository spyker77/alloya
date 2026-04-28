<script lang="ts" module>
	import { tv, type VariantProps } from 'tailwind-variants';

	export const buttonVariants = tv({
		base: 'inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-lg text-sm font-medium ring-offset-background transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:pointer-events-none disabled:opacity-50 [&_svg]:pointer-events-none [&_svg]:size-4 [&_svg]:shrink-0 cursor-pointer touch-manipulation select-none',
		variants: {
			variant: {
				default: 'btn-default bg-primary text-primary-foreground border border-primary',
				destructive: 'btn-destructive bg-destructive text-destructive-foreground border border-destructive',
				outline: 'btn-outline border border-input bg-background text-foreground',
				secondary: 'btn-secondary bg-secondary text-secondary-foreground border border-input',
				ghost: 'btn-ghost bg-transparent text-foreground',
				link: 'text-primary underline-offset-4 hover:underline',
				gradient: 'btn-gradient gradient-bg text-primary-foreground border-0'
			},
			size: {
				default: 'h-11 px-4 py-2.5',
				sm: 'h-10 rounded-lg px-3',
				lg: 'h-12 rounded-lg px-6',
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

	// Exported props type for external use
	export interface ButtonProps {
		variant?: ButtonVariant;
		size?: ButtonSize;
		class?: string;
		disabled?: boolean;
		type?: 'button' | 'submit' | 'reset';
		href?: string;
		children?: import('svelte').Snippet;
		[key: string]: unknown;
	}
</script>

<script lang="ts">
	import { cn } from '$lib/utils';

	let {
		class: className,
		variant = 'default',
		size = 'default',
		disabled = false,
		type = 'button',
		href,
		children,
		...restProps
	}: ButtonProps = $props();
</script>

{#if href}
	<a
		{href}
		class={cn(buttonVariants({ variant, size }), disabled && 'pointer-events-none opacity-50', className)}
		{...restProps}
	>
		{@render children?.()}
	</a>
{:else}
	<button {type} {disabled} class={cn(buttonVariants({ variant, size }), className)} {...restProps}>
		{@render children?.()}
	</button>
{/if}

<style>
	/* Primary buttons get a subtle brand glow (adapts to theme via CSS variable) */
	:global(.btn-default),
	:global(.btn-gradient) {
		box-shadow: 0 2px 10px color-mix(in srgb, var(--color-primary) 30%, transparent);
	}

	/* Hover states - color-only shift (shadow stays at resting size). */
	:global(.btn-default:hover:not(:disabled)) {
		background-color: var(--color-primary-hover);
	}

	:global(.btn-destructive:hover:not(:disabled)) {
		background-color: var(--color-destructive-hover);
	}

	:global(.btn-secondary:hover:not(:disabled)) {
		background-color: var(--color-secondary-hover);
	}

	/* Outline and ghost are neutral surfaces, not the filled aloe-green
	   secondary — they should tint toward the page background, not the brand
	   palette. Keeps hovers from flashing green on pages with no other green.
	   Buttons opting into a destructive tint (``text-destructive`` + Tailwind
	   ``hover:bg-destructive/10``) override this — we skip them here so the
	   lower-specificity utility wins. */
	:global(.btn-outline:not(.text-destructive):hover:not(:disabled)),
	:global(.btn-ghost:not(.text-destructive):hover:not(:disabled)) {
		background-color: var(--color-muted);
	}

	:global(.btn-gradient:hover:not(:disabled)) {
		filter: brightness(1.1);
	}

	/* Active states for touch feedback - scale + subtle push down */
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
	:global(.btn-secondary:active:not(:disabled)),
	:global(.btn-ghost:active:not(:disabled)) {
		background-color: var(--color-muted);
		transform: scale(0.98) translateY(1px);
	}

	:global(.btn-gradient:active:not(:disabled)) {
		background-color: var(--color-primary);
		opacity: 0.9;
		transform: scale(0.98) translateY(1px);
	}
</style>
