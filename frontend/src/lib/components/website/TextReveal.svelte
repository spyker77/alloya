<script lang="ts">
	import { cn } from '$lib/utils';

	import type { Snippet } from 'svelte';

	interface Props {
		class?: string;
		delay?: number;
		children: Snippet;
	}

	let { class: className, delay = 0, children }: Props = $props();

	let visible = $state(false);
	let el: HTMLSpanElement | undefined = $state();

	$effect(() => {
		if (!el) return;
		const observer = new IntersectionObserver(
			([entry]) => {
				if (entry.isIntersecting) {
					visible = true;
					observer.disconnect();
				}
			},
			{ threshold: 0.5 }
		);
		observer.observe(el);
		return () => observer.disconnect();
	});
</script>

<span bind:this={el} class={cn('inline-block', className)}>
	<span
		class={cn(
			'text-reveal-inner relative inline-block [clip-path:inset(-0.15em_100%_-0.15em_0)]',
			visible && '[animation:var(--animate-text-reveal-wipe)] [animation-delay:var(--text-reveal-delay,0ms)]'
		)}
		style:--text-reveal-delay="{delay}ms"
	>
		{@render children()}
	</span>
</span>
