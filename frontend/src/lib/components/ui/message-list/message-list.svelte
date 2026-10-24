<script lang="ts" module>
	export interface MessageListProps {
		class?: string;
		messages: unknown[];
		children?: import('svelte').Snippet;
		[key: string]: unknown;
	}
</script>

<script lang="ts">
	import * as m from '#lib/i18n/messages-shared.js';
	import { cn } from '#lib/utils/index.js';
	import { SCROLL_AT_BOTTOM_THRESHOLD_PX } from '#lib/constants.js';
	import { scrollBehavior } from '#lib/motion.js';
	import { ArrowDown } from '@lucide/svelte';

	let { class: className, messages = [], children, ...restProps }: MessageListProps = $props();

	let container: HTMLDivElement;
	let content: HTMLDivElement;
	let userHasScrolledUp = $state(false);
	let scrollTicking = false;

	function handleScroll(e: Event) {
		if (scrollTicking) return;
		scrollTicking = true;
		requestAnimationFrame(() => {
			const el = e.target as HTMLDivElement;
			const isAtBottom = el.scrollHeight - el.scrollTop - el.clientHeight < SCROLL_AT_BOTTOM_THRESHOLD_PX;
			userHasScrolledUp = !isAtBottom;
			scrollTicking = false;
		});
	}

	function scrollToBottom() {
		if (container) {
			container.scrollTo({
				top: container.scrollHeight,
				behavior: scrollBehavior()
			});
			userHasScrolledUp = false;
		}
	}

	export function scrollToIndex(index: number) {
		if (!container) return;
		const target = container.querySelector(`[data-message-index="${index}"]`) as HTMLElement | null;
		if (target) target.scrollIntoView({ behavior: scrollBehavior(), block: 'nearest' });
	}

	export function getIsUserScrolledUp(): boolean {
		return userHasScrolledUp;
	}

	$effect(() => {
		if (messages.length === 0) userHasScrolledUp = false;
	});

	$effect(() => {
		if (!content || typeof ResizeObserver === 'undefined') return;
		const observer = new ResizeObserver(() => {
			if (!userHasScrolledUp && container) container.scrollTo({ top: container.scrollHeight, behavior: 'instant' });
		});
		observer.observe(content);
		return () => observer.disconnect();
	});

	$effect(() => {
		if (messages.length > 0 && !userHasScrolledUp && container) {
			requestAnimationFrame(() => {
				if (container) {
					container.scrollTo({
						top: container.scrollHeight,
						behavior: scrollBehavior()
					});
				}
			});
		}
	});
</script>

<div class={cn('relative flex min-h-0 flex-1 flex-col overflow-hidden', className)} {...restProps}>
	<div class="flex-1 overflow-y-auto" bind:this={container} onscroll={handleScroll}>
		<div class="flex min-h-full flex-col" bind:this={content}>{@render children?.()}</div>
	</div>

	{#if userHasScrolledUp}
		<div class="absolute right-4 bottom-4 z-10">
			<button
				type="button"
				class="glass text-muted-foreground hover:text-foreground border-border shadow-soft-lg focus-visible:ring-ring inline-flex cursor-pointer items-center justify-center rounded-full border p-2 transition-colors focus-visible:ring-2 focus-visible:outline-none pointer-coarse:min-h-11 pointer-coarse:min-w-11"
				onclick={scrollToBottom}
				title={m.messagelist_scrolltolatest()}
			>
				<ArrowDown class="h-4 w-4" />
			</button>
		</div>
	{/if}
</div>
