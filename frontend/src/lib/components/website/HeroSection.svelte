<!--
  Structural wrapper for marketing-page hero sections.

  Single source of truth for the marketing-hero recipe:
    section + .website-container + centered content column.

  Standardises:
  - Vertical padding (`pt`/`pb`) per size tier — eliminates per-page drift.
  - Section semantics (`aria-label`) and conditional `overflow-hidden`
    when a decoration layer is rendered.
  - Centered max-width column inside, with an opt-in wider variant.

  Two size tiers:
  - `default` (about / contacts / partners / platform / solutions / assistants):
    pt-20 sm:pt-32 lg:pt-40 + pb-16 sm:pb-20
  - `signature` (home, pricing): bigger padding for the front-door pages —
    pt-20 sm:pt-40 lg:pt-52 + pb-20 sm:pb-28 lg:pb-32

  Pages pass a `decoration` snippet (e.g. `<VoiceOrb>`) for ambient
  backdrops. Content goes in `children` and is automatically centered.
-->
<script lang="ts">
	import { cn } from '$lib/utils';
	import type { Snippet } from 'svelte';

	interface Props {
		/** ARIA label for the <section>. Optional — when omitted, no attribute is emitted. */
		ariaLabel?: string;
		/** Vertical-padding tier. `signature` is reserved for front-door pages. */
		size?: 'default' | 'signature';
		/** Inner content max-width. `4xl` for pages with wider blocks (e.g. pricing cards). */
		maxWidth?: '3xl' | '4xl';
		/** Optional decoration rendered before content (e.g. `<VoiceOrb>`). When present, the section gains `overflow-hidden`. */
		decoration?: Snippet;
		/** Page-specific hero content (badges, headlines, demo widgets, etc.). */
		children: Snippet;
		/** Extra classes applied to the outer `<section>` — use sparingly (e.g. `min-h-[85dvh]` on the home hero). */
		class?: string;
	}

	let { ariaLabel, size = 'default', maxWidth = '3xl', decoration, children, class: className }: Props = $props();
</script>

<section
	aria-label={ariaLabel}
	class={cn(
		'relative',
		size === 'signature' ? 'pb-20 sm:pb-28 lg:pb-32' : 'pb-16 sm:pb-20',
		decoration && 'overflow-hidden',
		className
	)}
>
	{#if decoration}
		{@render decoration()}
	{/if}
	<div
		class={cn(
			'website-container relative',
			size === 'signature' ? 'pt-20 sm:pt-40 lg:pt-52' : 'pt-20 sm:pt-32 lg:pt-40'
		)}
	>
		<div class={cn('mx-auto text-center', maxWidth === '4xl' ? 'max-w-4xl' : 'max-w-3xl')}>
			{@render children()}
		</div>
	</div>
</section>
