<script lang="ts">
	import { createAvatar } from '@dicebear/core';
	import { identicon } from '@dicebear/collection';
	import { cn } from '$lib/utils';

	type Size = 'xs' | 'sm' | 'md' | 'lg' | 'xl';

	interface Props {
		/** Assistant UUID. Default seed for the identicon fallback. Leave empty
		 *  when the assistant hasn't been persisted yet (use ``seed`` then). */
		id?: string;
		/** Display name; used for alt text and as the default seed when both
		 *  ``id`` and ``seed`` are empty (create-flow preview). */
		name: string;
		/** Explicit seed override — wins over ``id``. Pass the in-progress
		 *  ``name`` here on the create page so the preview identicon mutates
		 *  as the operator types. */
		seed?: string;
		/** Signed URL of a custom avatar. When null/undefined the DiceBear fallback is used. */
		avatarUrl?: string | null;
		/** Visual size. xs=24px, sm=32px, md=40px, lg=64px, xl=96px. */
		size?: Size;
		/** Override alt text. Defaults to the name. */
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

	// Module-level cache: the DiceBear SVG is deterministic per id, so the
	// same identicon renders dozens of times on a dense page (list + detail
	// header + leaderboard). Keyed by id only since the color is fixed
	// (brand primary) — no role tint, no background fill.
	const dataUriCache = new Map<string, string>();

	// Brand fuchsia used for every identicon pattern. Derived from the
	// light-mode ``--color-primary`` (hsl(292 80% 46%)) baked to hex because
	// DiceBear resolves colors at generation time. Chosen to read well on
	// both themes — dark enough to pop on white, saturated enough on dark.
	// If brand tokens shift, update here and invalidate the cache.
	const BRAND_PRIMARY_HEX = 'BA17D3';

	function generateFallback(id: string): string {
		const cached = dataUriCache.get(id);
		if (cached) return cached;
		const uri = createAvatar(identicon, {
			seed: id,
			// Single-color symmetric pattern. ``rowColor`` is a flat array
			// in DiceBear identicon — each cell picks from it deterministically
			// from the seed, so one entry = every cell same color.
			rowColor: [BRAND_PRIMARY_HEX],
			// No background fill — the shape sits directly on the surrounding
			// surface, inheriting the dashboard's dark/light mood.
			backgroundColor: ['transparent']
		}).toDataUri();
		dataUriCache.set(id, uri);
		return uri;
	}

	// Brand-colored identicon — pure identity signal, no role coding.
	// Role lives in other chrome (list columns, badges, headers). Upload
	// still wins when a custom image is present.
	// Seed precedence: explicit ``seed`` → ``id`` → ``name``. The name
	// fallback covers the create-flow preview where no id exists yet.
	const fallbackUrl = $derived(generateFallback(seed || id || name));

	const src = $derived(avatarUrl || fallbackUrl);
	const resolvedAlt = $derived(alt ?? name);

	let imgFailed = $state(false);
	function handleImageError() {
		// If the user's upload 404s (expired signed URL, deleted object)
		// silently drop back to the DiceBear seed rather than showing a
		// broken-image icon.
		if (!imgFailed) imgFailed = true;
	}

	const resolvedSrc = $derived(imgFailed ? fallbackUrl : src);

	// ``isFallback`` drives presentation: the generated identicon sits on
	// the surrounding surface with no fill (bg-transparent), while uploaded
	// photos keep the ``bg-muted`` placeholder so a broken image doesn't
	// collapse the row before onerror fires. No ring on either path — the
	// avatar is pure identity, role cue lives elsewhere in the UI.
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
