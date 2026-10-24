<script lang="ts">
	import { cn } from '#lib/utils/index.js';

	import type { Snippet } from 'svelte';

	interface Props {
		class?: string;
		delay?: number;
		children: Snippet;
	}

	let { class: className, delay = 0, children }: Props = $props();
</script>

<span class={cn('inline-block', className)}>
	<span
		class="text-reveal-inner relative inline-block [animation:var(--animate-text-reveal-wipe)] [animation-delay:var(--text-reveal-delay,0ms)]"
		style:--text-reveal-delay="{delay}ms"
	>
		{@render children()}
	</span>
</span>
