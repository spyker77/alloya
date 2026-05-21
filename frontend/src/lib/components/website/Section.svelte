<script lang="ts">
	import { cn } from '$lib/utils';
	import type { Snippet } from 'svelte';

	interface Props {
		/** `bottom` omits top padding — for the first section after a hero. */
		pad?: 'both' | 'bottom';
		ariaLabel?: string;
		class?: string;
		children: Snippet;
	}

	let { pad = 'both', ariaLabel, class: className, children }: Props = $props();

	const PAD = {
		both: 'py-20 sm:py-28 lg:py-32',
		bottom: 'pb-20 sm:pb-28 lg:pb-32'
	} as const;
</script>

<section aria-label={ariaLabel} class={cn(PAD[pad], className)}>
	{@render children()}
</section>
