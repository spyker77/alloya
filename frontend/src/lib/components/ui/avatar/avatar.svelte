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

	const dataUriCache = new Map<string, string>();

	const BRAND_PRIMARY_HEX = 'BA17D3';

	function generateFallback(id: string): string {
		const cached = dataUriCache.get(id);
		if (cached) return cached;
		const uri = createAvatar(identicon, {
			seed: id,
			rowColor: [BRAND_PRIMARY_HEX],
			// No background fill — the shape sits directly on the surrounding
			// surface, inheriting the dashboard's dark/light mood.
			backgroundColor: ['transparent']
		}).toDataUri();
		dataUriCache.set(id, uri);
		return uri;
	}

	const fallbackUrl = $derived(generateFallback(seed || id || name));

	const src = $derived(avatarUrl || fallbackUrl);
	const resolvedAlt = $derived(alt ?? name);

	let imgFailed = $state(false);
	function handleImageError() {
		if (!imgFailed) imgFailed = true;
	}

	const resolvedSrc = $derived(imgFailed ? fallbackUrl : src);

	const isFallback = $derived(resolvedSrc === fallbackUrl);
</script>

<img
	src={resolvedSrc}
	alt={resolvedAlt}
	class={cn(
		'inline-block shrink-0 rounded-full object-cover',
		isFallback ? 'bg-transparent' : 'bg-muted',
		SIZE_CLASSES[size],
		className
	)}
	loading="lazy"
	decoding="async"
	onerror={handleImageError}
/>
