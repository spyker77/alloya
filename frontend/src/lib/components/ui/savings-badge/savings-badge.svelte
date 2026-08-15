<script lang="ts">
	import { cn } from '$lib/utils';
	import { Gift } from 'lucide-svelte';

	let { text, class: className }: { text: string; class?: string } = $props();
</script>

<span
	class={cn(
		'bg-success-muted text-success-700 items-center gap-1.5 rounded-full px-3 py-1 text-sm font-medium whitespace-nowrap',
		className
	)}
>
	<Gift class="h-4 w-4" aria-hidden="true" />
	<span>{text}</span>
</span>
