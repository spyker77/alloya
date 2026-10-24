<script lang="ts">
	import { cn } from '#lib/utils/index.js';
	import { avatarBlendPct, avatarInitial } from './helpers';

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

	const initial = $derived(avatarInitial(name));
	const pct = $derived(avatarBlendPct(seed || id || name));
	const resolvedAlt = $derived(alt ?? name);

	let failedUrl = $state<string | null>(null);
	function handleImageError() {
		failedUrl = avatarUrl ?? null;
	}

	const showFallback = $derived(!avatarUrl || avatarUrl === failedUrl);
</script>

{#if showFallback}
	<span
		class={cn(
			'inline-flex shrink-0 items-center justify-center rounded-full leading-none font-semibold text-white select-none',
			SIZE_CLASSES[size],
			className
		)}
		style="--chip: color-mix(in oklch, var(--color-accent), var(--color-primary) {pct}%); background-image: linear-gradient(140deg, color-mix(in oklch, var(--chip), black 12%), color-mix(in oklch, var(--chip), black 30%));"
		role="img"
		aria-label={resolvedAlt}
	>
		{initial}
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
