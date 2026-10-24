<script lang="ts">
	import type { Snippet } from 'svelte';
	import type { HTMLAnchorAttributes } from 'svelte/elements';
	import { cn } from '#lib/utils/index.js';
	import TableCell from './table-cell.svelte';

	let {
		href,
		primary = false,
		class: className,
		onclick,
		children
	}: {
		href: string;
		primary?: boolean;
		class?: string;
		onclick?: HTMLAnchorAttributes['onclick'];
		children?: Snippet;
	} = $props();

	function handleClick(event: MouseEvent & { currentTarget: EventTarget & HTMLAnchorElement }) {
		const selection = window.getSelection();
		if (
			event.detail > 0 &&
			!event.metaKey &&
			!event.ctrlKey &&
			!event.shiftKey &&
			!event.altKey &&
			selection &&
			!selection.isCollapsed &&
			selection.rangeCount > 0 &&
			selection.getRangeAt(0).intersectsNode(event.currentTarget)
		) {
			event.preventDefault();
			return;
		}
		onclick?.(event);
	}
</script>

<TableCell class={cn('relative isolate', className)}>
	<a
		{href}
		onclick={handleClick}
		draggable="false"
		tabindex={primary ? 0 : -1}
		class="focus-visible:after:ring-ring block select-text after:absolute after:inset-0 after:z-0 focus-visible:outline-none focus-visible:after:ring-2 focus-visible:after:ring-inset"
	>
		<div class="relative z-10">{@render children?.()}</div>
	</a>
</TableCell>
