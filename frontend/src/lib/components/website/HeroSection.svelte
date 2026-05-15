<script lang="ts">
	import { cn } from '$lib/utils';
	import type { Snippet } from 'svelte';

	interface Props {
		/** ARIA label for the <section>. Optional — when omitted, no attribute is emitted. */
		ariaLabel?: string;
		/** Vertical-padding tier. `immersive` fills the viewport on xl+ (1280px+). */
		size?: 'default' | 'signature' | 'immersive';
		/** Inner content max-width. `4xl` for pages with wider blocks (e.g. pricing cards). */
		maxWidth?: '3xl' | '4xl';
		/** Optional decoration rendered before content (e.g. `<VoiceOrb>`). When present, the section gains `overflow-hidden`. */
		decoration?: Snippet;
		/** Page-specific hero content (badges, headlines, demo widgets, etc.). */
		children: Snippet;
		/** Extra classes applied to the outer `<section>` — use sparingly. */
		class?: string;
	}

	let { ariaLabel, size = 'default', maxWidth = '3xl', decoration, children, class: className }: Props = $props();

	const SIZE_CLASSES = {
		default: {
			section: 'pb-16 sm:pb-20',
			container: 'pt-20 sm:pt-32 lg:pt-40'
		},
		signature: {
			section: 'pb-20 sm:pb-28 lg:pb-32',
			container: 'pt-20 sm:pt-40 lg:pt-52'
		},
		immersive: {
			section: 'pb-20 sm:pb-28 xl:pb-0 xl:flex xl:min-h-screen xl:flex-col xl:justify-center',
			container: 'pt-24 sm:pt-40 xl:pt-0'
		}
	} as const;

	const sizeClasses = $derived(SIZE_CLASSES[size]);
</script>

<section aria-label={ariaLabel} class={cn('relative', sizeClasses.section, decoration && 'overflow-hidden', className)}>
	{#if decoration}
		{@render decoration()}
	{/if}
	<div class={cn('website-container relative', sizeClasses.container)}>
		<div class={cn('mx-auto text-center', maxWidth === '4xl' ? 'max-w-4xl' : 'max-w-3xl')}>
			{@render children()}
		</div>
	</div>
</section>
