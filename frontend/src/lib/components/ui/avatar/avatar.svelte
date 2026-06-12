<script lang="ts">
	import { createAvatar } from '@dicebear/core';
	import { identicon } from '@dicebear/collection';
	import { cn } from '$lib/utils';

	type Size = 'xs' | 'sm' | 'md' | 'lg' | 'xl';

	interface Props {
		id?: string;
		name: string;
		seed?: string;
		avatarUrl?: string | null;
		size?: Size;
		alt?: string;
		class?: string;
	}

	let { id = '', name, seed, avatarUrl = null, size = 'md', alt, class: className }: Props = $props();

	const SIZE_CLASSES: Record<Size, string> = {
		xs: 'h-6 w-6 text-[10px]',
		sm: 'h-8 w-8 text-xs',
		md: 'h-10 w-10 text-sm',
		lg: 'h-16 w-16 text-lg',
		xl: 'h-24 w-24 text-2xl'
	};

	// Dicebear can't parse oklch() and naively prefixes `#`, so we feed it a
	// sentinel hex and string-replace with `currentColor` afterward. The SVG
	// then inherits the host's CSS color (--color-primary via text-primary).
	// No JS-side hex literal needed — app.css remains the single source of truth.
	const SVG_COLOR_SENTINEL = 'a1b2c3';
	const svgCache = new Map<string, string>();

	function generateIdenticonSvg(seedValue: string): string {
		const cached = svgCache.get(seedValue);
		if (cached) return cached;
		const raw = createAvatar(identicon, {
			seed: seedValue,
			rowColor: [SVG_COLOR_SENTINEL],
			backgroundColor: ['transparent']
		}).toString();
		const themed = raw.replace(new RegExp(`#${SVG_COLOR_SENTINEL}`, 'gi'), 'currentColor');
		svgCache.set(seedValue, themed);
		return themed;
	}

	const seedValue = $derived(seed || id || name);
	const identiconSvg = $derived(generateIdenticonSvg(seedValue));
	const resolvedAlt = $derived(alt ?? name);

	let imgFailed = $state(false);
	function handleImageError() {
		if (!imgFailed) imgFailed = true;
	}

	const showFallback = $derived(!avatarUrl || imgFailed);
</script>

{#if showFallback}
	<!-- Inline SVG so `currentColor` resolves against the wrapper's `text-primary`. -->
	<span
		class={cn(
			'text-primary bg-muted inline-block shrink-0 overflow-hidden rounded-full',
			SIZE_CLASSES[size],
			className
		)}
		role="img"
		aria-label={resolvedAlt}
	>
		<!-- eslint-disable-next-line svelte/no-at-html-tags -->
		{@html identiconSvg}
	</span>
{:else}
	<img
		src={avatarUrl}
		alt={resolvedAlt}
		class={cn('bg-muted inline-block shrink-0 rounded-full object-cover', SIZE_CLASSES[size], className)}
		loading="lazy"
		decoding="async"
		onerror={handleImageError}
	/>
{/if}
