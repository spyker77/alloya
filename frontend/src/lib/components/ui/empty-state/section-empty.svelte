<script lang="ts">
	import { cn } from '#lib/utils/index.js';
	import type { IconComponent } from '#lib/types.js';
	import type { Snippet } from 'svelte';

	interface Props {
		icon: IconComponent;
		title: string;
		description?: string;
		class?: string;
		children?: Snippet;
	}

	let { icon: Icon, title, description, class: className, children }: Props = $props();
</script>

<div class={cn('text-muted-foreground py-12 text-center', className)}>
	<Icon class="mx-auto mb-4 h-12 w-12 opacity-50" strokeWidth={1.5} />
	<p>{title}</p>
	{#if description}<p class="mt-1 text-sm">{description}</p>{/if}
	{#if children}{@render children()}{/if}
</div>
