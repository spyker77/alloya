<script lang="ts">
	import { cn } from '#lib/utils/index.js';
	import type { Snippet } from 'svelte';

	interface Props {
		ariaLabel?: string;
		class?: string;
		children: Snippet;
	}

	let { ariaLabel, class: className, children }: Props = $props();
</script>

<section aria-label={ariaLabel} class={cn('pb-24 sm:pb-36 lg:pb-48', className)}>
	{@render children()}
</section>
