<script lang="ts">
	import type { Snippet } from 'svelte';
	import { cn } from '#lib/utils/index.js';

	interface Props {
		align?: 'left' | 'center';
		class?: string;
		title: Snippet;
		subtitle?: Snippet;
	}

	let { align = 'center', class: className, title, subtitle }: Props = $props();
</script>

<div class={cn('mb-12 max-w-3xl sm:mb-16 lg:mb-20', align === 'center' && 'mx-auto text-center', className)}>
	<h2 class="text-foreground text-3xl font-bold tracking-tight text-balance sm:text-4xl lg:text-5xl">
		{@render title()}
	</h2>
	{#if subtitle}
		<p class="text-muted-foreground mt-4 text-lg text-pretty sm:text-xl">
			{@render subtitle()}
		</p>
	{/if}
</div>
