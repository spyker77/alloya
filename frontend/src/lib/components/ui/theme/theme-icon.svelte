<script lang="ts">
	import { Sun, Moon } from 'lucide-svelte';
	import { cn } from '$lib/utils';

	let { class: className }: { class?: string } = $props();
</script>

<Sun class={cn('hidden dark:block', className)} aria-hidden="true" />
<Moon class={cn('dark:hidden', className)} aria-hidden="true" />
