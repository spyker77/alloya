<script lang="ts">
	import * as m from '#lib/i18n/messages-website.js';
	import type { Snippet } from 'svelte';
	import { cn } from '#lib/utils/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import Section from './Section.svelte';

	interface Props {
		title: string;
		subtitle: string;
		compact?: boolean;
		label?: string;
		class?: string;
		primaryHref?: string;
		primaryLabel?: string;
		secondaryHref?: string;
		secondaryLabel?: string;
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

<Section ariaLabel={sectionLabel} class={cn('relative', className)}>
	<div class="website-container relative">
		<div
			class="surface border-surface-border shadow-soft-lg mx-auto max-w-2xl rounded-3xl border p-8 text-center sm:p-12"
		>
			<h2
				class={cn(
					'text-foreground font-bold tracking-tight text-balance',
					compact ? 'text-2xl sm:text-3xl' : 'text-3xl sm:text-4xl'
				)}
			>
				{title}
			</h2>
			<p class={cn('text-muted-foreground text-pretty', compact ? 'mt-3 text-base' : 'mt-4 text-lg')}>
				{subtitle}
			</p>

			{#if children}
				{@render children()}
			{:else if primaryHref}
				<ActionGroup layout="adaptive" class="mt-8 justify-center">
					<Button href={primaryHref} variant="default" size="lg" class="px-8">
						{resolvedPrimaryLabel}
					</Button>
					<Button href={secondaryHref} variant="outline" size="lg" class="px-8">
						{resolvedSecondaryLabel}
					</Button>
				</ActionGroup>
			{/if}
		</div>
	</div>
</Section>
