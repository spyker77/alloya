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
	class="surface border-surface-border shadow-soft hover:shadow-soft-lg group card-interactive flex flex-col items-center gap-3 rounded-xl border p-5 text-center"
>
	{@render tile()}
	<p class="text-foreground text-sm font-semibold">{label}</p>
	{#if description}
		<p class="text-muted-foreground line-clamp-2 text-xs">{description}</p>
	{/if}
</a>
