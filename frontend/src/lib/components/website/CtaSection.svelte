<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import type { Snippet } from 'svelte';
	import { cn } from '$lib/utils';
	import { Button } from '$lib/components/ui/button';

	interface Props {
		title: string;
		subtitle: string;
		/** Use smaller heading/subtitle for secondary CTAs */
		compact?: boolean;
		/** aria-label for the section (i18n'd) */
		label?: string;
		/** Override section-level classes (padding, etc.) */
		class?: string;
		/** Primary (gradient) button href. When provided, renders the default two-button layout. */
		primaryHref?: string;
		/** Primary button label. Defaults to `m.website_cta_primary()`. */
		primaryLabel?: string;
		/** Secondary (outline) button href. Defaults to '/register'. */
		secondaryHref?: string;
		/** Secondary button label. Defaults to `m.website_pricing_alt_cta_register()`. */
		secondaryLabel?: string;
		/** Custom inner content — overrides the built-in button layout when provided. */
		children?: Snippet;
	}

	let {
		title,
		subtitle,
		compact = false,
		label,
		class: className,
		primaryHref,
		primaryLabel,
		secondaryHref = '/register',
		secondaryLabel,
		children
	}: Props = $props();

	const sectionLabel = $derived(label ?? m.website_sections_getstarted());
	const resolvedPrimaryLabel = $derived(primaryLabel ?? m.website_cta_primary());
	const resolvedSecondaryLabel = $derived(secondaryLabel ?? m.website_pricing_alt_cta_register());
</script>

<section aria-label={sectionLabel} class={cn('relative overflow-hidden py-20 sm:py-28 lg:py-32', className)}>
	<div class="website-container relative">
		<div class="glow-border glass shadow-soft-lg mx-auto max-w-2xl rounded-3xl p-8 text-center sm:p-12">
			<h2
				class={cn(
					'text-foreground font-bold tracking-tight',
					compact ? 'text-2xl sm:text-3xl' : 'text-3xl sm:text-4xl'
				)}
			>
				{title}
			</h2>
			<p class={cn('text-muted-foreground', compact ? 'mt-3 text-base' : 'mt-4 text-lg')}>
				{subtitle}
			</p>

			{#if children}
				{@render children()}
			{:else if primaryHref}
				<div class="mt-8 flex flex-col items-center justify-center gap-3 sm:flex-row">
					<Button href={primaryHref} variant="gradient" size="lg" class="rounded-xl px-8">
						{resolvedPrimaryLabel}
					</Button>
					<Button href={secondaryHref} variant="outline" size="lg" class="rounded-xl px-8">
						{resolvedSecondaryLabel}
					</Button>
				</div>
			{/if}
		</div>
	</div>
</section>
