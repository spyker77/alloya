<script lang="ts">
	import { scrollBehavior } from '$lib/motion';
	import { scrollHints } from './helpers';
	import { page } from '$app/state';
	import { cn } from '$lib/utils';
	import { onMount, untrack, type Component } from 'svelte';
	import { fly } from 'svelte/transition';
	import { prefersReducedMotion, motionMs } from '$lib/motion';
	import * as m from '$lib/i18n/messages-shared';
	import type { IconComponent } from '$lib/types';

	interface ChildItem {
		href?: string;
		action?: () => void;
		label: () => string;
		icon: IconComponent;
		colorClass: string;
		description?: () => string;
		heading?: () => string;
	}

	interface TabItem {
		key?: string;
		href?: string;
		action?: () => void;
		label: () => string;
		labelComponent?: Component;
		icon: IconComponent;
		isActive?: () => boolean;
		children?: ChildItem[];
	}

	interface Props {
		items: TabItem[];
		hidden?: boolean;
		class?: string;
	}

	let { items, hidden = false, class: className }: Props = $props();

	let scrollContainerEl = $state<HTMLElement | null>(null);
	let navEl = $state<HTMLElement | null>(null);
	let tabEls = $state<(HTMLElement | null)[]>([]);

	// Sliding pill indicator state
	let indicatorLeft = $state(0);
	let indicatorWidth = $state(0);
	let indicatorHeight = $state(0);
	let indicatorReady = $state(false);

	// Sub-menu flyout state
	let openChildrenIndex = $state(-1);

	let canScrollLeft = $state(false);
	let canScrollRight = $state(false);

	function measureScrollHints() {
		const el = scrollContainerEl;
		if (!el) return;
		const hints = scrollHints(el.scrollLeft, el.clientWidth, el.scrollWidth);
		canScrollLeft = hints.left;
		canScrollRight = hints.right;
	}

	const activeIndex = $derived(
		items.findIndex((item) => {
			if (item.isActive) return item.isActive();
			if (!item.href) return false;
			return page.url.pathname === item.href || (item.href !== '/dashboard' && page.url.pathname.startsWith(item.href));
		})
	);

	const openChildren = $derived(openChildrenIndex >= 0 ? items[openChildrenIndex]?.children : undefined);

	function measureIndicator() {
		const idx = activeIndex;
		if (idx < 0 || !scrollContainerEl) {
			indicatorReady = false;
			return;
		}
		const el = tabEls[idx];
		if (!el) {
			indicatorReady = false;
			return;
		}
		// offsetLeft/offsetWidth are relative to the offset parent (the scroll container),
		// so they stay correct regardless of scroll position.
		indicatorLeft = el.offsetLeft;
		indicatorWidth = el.offsetWidth;
		indicatorHeight = el.offsetHeight;
		indicatorReady = true;
	}

	function handleTabClick(index: number) {
		const item = items[index];
		if (item.children) {
			// Toggle: open if closed, close if already open
			openChildrenIndex = openChildrenIndex === index ? -1 : index;
		} else {
			openChildrenIndex = -1;
		}
	}

	// Close sub-menu on route change
	$effect(() => {
		// eslint-disable-next-line @typescript-eslint/no-unused-expressions -- reactive dependency tracking
		page.url.pathname;
		openChildrenIndex = -1;
	});

	// Close sub-menu on click outside
	function handleClickOutside(event: MouseEvent) {
		if (openChildrenIndex < 0) return;
		if (navEl && !navEl.contains(event.target as Node)) {
			openChildrenIndex = -1;
		}
	}

	function measure() {
		measureIndicator();
		measureScrollHints();
	}

	$effect(() => {
		const idx = activeIndex;
		if (idx < 0) return;
		untrack(() => {
			const el = tabEls[idx];
			el?.scrollIntoView({ behavior: scrollBehavior(), block: 'nearest', inline: 'center' });
			requestAnimationFrame(measure);
		});
	});

	onMount(() => {
		requestAnimationFrame(measure);

		const ro = new ResizeObserver(measure);
		if (scrollContainerEl) ro.observe(scrollContainerEl);
		measure();

		document.addEventListener('click', handleClickOutside, true);

		return () => {
			ro.disconnect();
			document.removeEventListener('click', handleClickOutside, true);
		};
	});
</script>

<div
	bind:this={navEl}
	class={cn(
		'fixed right-4 bottom-[calc(0.5rem+env(safe-area-inset-bottom))] left-4 z-50 [view-transition-name:bottom-tab-bar] sm:right-6 sm:left-6 lg:hidden',
		hidden && 'pointer-events-none opacity-0'
	)}
>
	<!-- Sub-menu flyout card -->
	{#if openChildren}
		<div
			transition:fly={{ y: 6, duration: prefersReducedMotion.current ? 0 : motionMs('--motion-fast', 150) }}
			class="glass shadow-soft-lg border-border mb-2 max-h-[60vh] overflow-y-auto rounded-xl border p-2"
			role="menu"
		>
			{#each openChildren as child, ci (child.href ?? `action-${ci}`)}
				{#if child.heading}
					<p
						class={cn(
							'text-muted-foreground px-3 pb-2 text-xs font-semibold tracking-wider uppercase',
							ci === 0 ? 'pt-1' : 'border-border mt-2 border-t pt-3'
						)}
					>
						{child.heading()}
					</p>
				{/if}
				{#if child.href}
					<a
						href={child.href}
						aria-current={page.url.pathname === child.href ? 'page' : undefined}
						role="menuitem"
						class="hover:bg-muted active:bg-muted flex items-center gap-3 rounded-lg px-3 py-2.5 transition-colors"
						onclick={() => (openChildrenIndex = -1)}
					>
						<div class={cn('flex h-7 w-7 shrink-0 items-center justify-center rounded-md', child.colorClass)}>
							<child.icon class="h-3.5 w-3.5 text-white" aria-hidden="true" />
						</div>
						<div class="min-w-0 flex-1">
							<p class="text-foreground text-sm font-medium">{child.label()}</p>
							{#if child.description}
								<p class="text-muted-foreground truncate text-xs">{child.description()}</p>
							{/if}
						</div>
					</a>
				{:else if child.action}
					<button
						type="button"
						role="menuitem"
						class="hover:bg-muted active:bg-muted flex w-full cursor-pointer items-center gap-3 rounded-lg px-3 py-2.5 transition-colors"
						onclick={() => {
							openChildrenIndex = -1;
							child.action!();
						}}
					>
						<div class={cn('flex h-7 w-7 shrink-0 items-center justify-center rounded-md', child.colorClass)}>
							<child.icon class="h-3.5 w-3.5 text-white" aria-hidden="true" />
						</div>
						<div class="min-w-0 flex-1 text-left">
							<p class="text-foreground text-sm font-medium">{child.label()}</p>
							{#if child.description}
								<p class="text-muted-foreground truncate text-xs">{child.description()}</p>
							{/if}
						</div>
					</button>
				{/if}
			{/each}
		</div>
	{/if}

	<!-- Tab bar -->
	<nav
		class={cn(
			'glass shadow-soft-lg border-border duration-fast relative overflow-hidden rounded-xl border transition-opacity',
			className
		)}
		aria-label={m.aria_navigation()}
	>
		{#if canScrollLeft}
			<div
				class="from-card pointer-events-none absolute inset-y-0 left-0 z-10 w-8 rounded-l-xl bg-gradient-to-r to-transparent"
				aria-hidden="true"
			></div>
		{/if}
		{#if canScrollRight}
			<div
				class="from-card pointer-events-none absolute inset-y-0 right-0 z-10 w-8 rounded-r-xl bg-gradient-to-l to-transparent"
				aria-hidden="true"
			></div>
		{/if}
		<div
			bind:this={scrollContainerEl}
			class="scrollbar-hide relative flex items-stretch overflow-x-auto p-1"
			onscroll={measure}
		>
			<!-- Sliding pill indicator -->
			{#if indicatorReady && activeIndex >= 0}
				<div
					class="bg-muted ease-spring duration-fast pointer-events-none absolute top-1 rounded-[calc(var(--radius-xl)-4px)] transition-[left,width]"
					style:left="{indicatorLeft}px"
					style:width="{indicatorWidth}px"
					style:height="{indicatorHeight}px"
				></div>
			{/if}

			{#each items as item, i (item.key ?? item.href ?? i)}
				{@const isActive = i === activeIndex}
				{#if item.children}
					<button
						type="button"
						bind:this={tabEls[i]}
						onclick={() => handleTabClick(i)}
						data-pressable
						class={cn(
							'relative flex min-h-[48px] min-w-[4.5rem] shrink-0 cursor-pointer flex-col items-center justify-center gap-0.5 px-3 py-2 text-[10px] font-medium transition-colors',
							isActive || openChildrenIndex === i ? 'text-foreground' : 'text-muted-foreground active:text-foreground'
						)}
						aria-label={item.label()}
						aria-current={isActive ? 'page' : undefined}
						aria-expanded={openChildrenIndex === i}
						aria-haspopup="menu"
					>
						<item.icon class="h-5 w-5 shrink-0" aria-hidden="true" />
						<span class="leading-tight whitespace-nowrap">
							{#if item.labelComponent}<item.labelComponent />{:else}{item.label()}{/if}
						</span>
					</button>
				{:else if item.action}
					<button
						type="button"
						bind:this={tabEls[i]}
						onclick={() => {
							handleTabClick(i);
							item.action!();
						}}
						data-pressable
						class={cn(
							'relative flex min-h-[48px] min-w-[4.5rem] shrink-0 cursor-pointer flex-col items-center justify-center gap-0.5 px-3 py-2 text-[10px] font-medium transition-colors',
							isActive ? 'text-foreground' : 'text-muted-foreground active:text-foreground'
						)}
						aria-label={item.label()}
						aria-expanded={isActive}
						aria-haspopup="dialog"
					>
						<item.icon class="h-5 w-5 shrink-0" aria-hidden="true" />
						<span class="leading-tight whitespace-nowrap">
							{#if item.labelComponent}<item.labelComponent />{:else}{item.label()}{/if}
						</span>
					</button>
				{:else}
					<a
						bind:this={tabEls[i]}
						href={item.href}
						onclick={() => handleTabClick(i)}
						data-pressable
						class={cn(
							'relative flex min-h-[48px] min-w-[4.5rem] shrink-0 flex-col items-center justify-center gap-0.5 px-3 py-2 text-[10px] font-medium transition-colors',
							isActive ? 'text-foreground' : 'text-muted-foreground active:text-foreground'
						)}
						aria-label={item.label()}
						aria-current={isActive ? 'page' : undefined}
					>
						<item.icon class="h-5 w-5 shrink-0" aria-hidden="true" />
						<span class="leading-tight whitespace-nowrap">
							{#if item.labelComponent}<item.labelComponent />{:else}{item.label()}{/if}
						</span>
					</a>
				{/if}
			{/each}
		</div>
	</nav>
</div>
