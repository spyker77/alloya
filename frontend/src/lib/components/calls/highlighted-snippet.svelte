<script lang="ts">
	import { parseSnippet } from '#lib/utils/snippet.js';

	let { text }: { text: string } = $props();

	const parts = $derived(parseSnippet(text));
</script>

<span class="text-muted-foreground text-xs"
	>{#each parts as p, i (i)}{#if p.highlighted}<em class="text-foreground font-medium not-italic">{p.text}</em
			>{:else}{p.text}{/if}{/each}</span
>
