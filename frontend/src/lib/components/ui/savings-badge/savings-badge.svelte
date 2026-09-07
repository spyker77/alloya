<script lang="ts">
	import { cn } from '$lib/utils';
	import { Gift } from '@lucide/svelte';

	let { text, class: className }: { text: string; class?: string } = $props();
</script>

<span
	class={cn(
		'bg-success-muted text-success-700 max-w-full min-w-0 items-center gap-1.5 rounded-full px-3 py-1 text-sm font-medium',
		className
	)}
>
	<Gift class="h-4 w-4 shrink-0" aria-hidden="true" />
	<span class="min-w-0 text-pretty">{text}</span>
</span>
