<script lang="ts">
	import { Sun, Moon, type IconProps } from '@lucide/svelte';
	import { cn } from '#lib/utils/index.js';

	let { class: className }: { class?: IconProps['class'] } = $props();
</script>

<Sun class={cn('hidden dark:block', className)} aria-hidden="true" />
<Moon class={cn('dark:hidden', className)} aria-hidden="true" />
