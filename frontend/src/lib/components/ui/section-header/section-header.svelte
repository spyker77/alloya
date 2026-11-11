<script lang="ts">
	import type { Snippet } from 'svelte';
	import { cn } from '#lib/utils/index.js';

	interface Props {
		title: string;
		description?: string;
		class?: string;
		children?: Snippet;
	}

	let { title, description, class: className, children }: Props = $props();
</script>

<div class={cn('flex flex-wrap items-center justify-between gap-4', className)}>
	<div class="min-w-0 flex-1 basis-64">
		<h2 class="text-2xl font-semibold tracking-tight">{title}</h2>
		{#if description}<p class="text-muted-foreground text-sm">{description}</p>{/if}
	</div>
	{#if children}
		<div class="w-full overflow-x-auto @xl:w-[31rem]">
			{@render children()}
		</div>
	{/if}
</div>
