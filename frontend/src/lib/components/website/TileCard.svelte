<script lang="ts">
	import type { Snippet } from 'svelte';

	interface Props {
		href: string;
		label: string;
		description?: string;
		tile: Snippet;
	}

	let { href, label, description, tile }: Props = $props();
</script>

<a
	{href}
	data-pressable
	class="surface border-surface-border shadow-soft hover:shadow-soft-lg group card-interactive grid grid-rows-subgrid items-start justify-items-center gap-3 rounded-xl border p-5 text-center"
	class:row-span-3={!!description}
	class:row-span-2={!description}
>
	{@render tile()}
	<p class="text-foreground text-sm font-semibold">{label}</p>
	{#if description}
		<p class="text-muted-foreground text-xs">{description}</p>
	{/if}
</a>
