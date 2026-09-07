<script lang="ts">
	import { Tabs } from 'bits-ui';
	import { cn } from '$lib/utils';
	import type { IconComponent } from '$lib/types';

	interface Tab {
		id: string;
		label: string;
		icon?: IconComponent;
		hidden?: boolean;
	}

	interface Props {
		tabs: Tab[];
		activeTab: string;
		onTabChange: (tabId: string) => void;
		class?: string;
	}

	let { tabs, activeTab, onTabChange, class: className }: Props = $props();

	const visibleTabs = $derived(tabs.filter((t) => !t.hidden));
	const hasIcons = $derived(visibleTabs.some((t) => t.icon));

	let wrapperEl = $state<HTMLElement | null>(null);

	function revealActiveTab(wrapper: HTMLElement) {
		const list = wrapper.querySelector<HTMLElement>('[role="tablist"]');
		const active = list?.querySelector<HTMLElement>('[data-state="active"]');
		if (!list || !active) return;

		const listRect = list.getBoundingClientRect();
		const activeRect = active.getBoundingClientRect();
		if (activeRect.left >= listRect.left && activeRect.right <= listRect.right) return;

		const instant = document.hidden || window.matchMedia('(prefers-reduced-motion: reduce)').matches;
		const centered = activeRect.left - listRect.left - (listRect.width - activeRect.width) / 2;
		list.scrollTo({ left: list.scrollLeft + centered, behavior: instant ? 'auto' : 'smooth' });
	}

	$effect(() => {
		void activeTab;
		void visibleTabs;
		if (wrapperEl) revealActiveTab(wrapperEl);
	});

	$effect(() => {
		const wrapper = wrapperEl;
		if (!wrapper) return;
		const observer = new ResizeObserver(() => revealActiveTab(wrapper));
		observer.observe(wrapper);
		return () => observer.disconnect();
	});
</script>

<div bind:this={wrapperEl}>
	<Tabs.Root value={activeTab} onValueChange={onTabChange} activationMode="automatic">
		<Tabs.List
			class={cn(
				'border-border flex gap-1 border-b',
				'-mx-4 overflow-x-auto px-4 sm:mx-0 sm:flex-wrap sm:px-0',
				className
			)}
		>
			{#each visibleTabs as tab (tab.id)}
				<Tabs.Trigger
					value={tab.id}
					class={cn(
						'cursor-pointer border-b-2 px-3 text-sm font-medium whitespace-nowrap transition-colors',
						hasIcons ? 'py-3 sm:py-2' : 'py-2',
						'data-[state=active]:border-primary data-[state=active]:text-primary',
						'data-[state=inactive]:text-muted-foreground data-[state=inactive]:hover:text-foreground data-[state=inactive]:border-transparent'
					)}
				>
					{#if tab.icon}
						{@const Icon = tab.icon}
						<span class="flex items-center gap-2">
							<Icon class="h-4 w-4" />
							{tab.label}
						</span>
					{:else}
						{tab.label}
					{/if}
				</Tabs.Trigger>
			{/each}
		</Tabs.List>
	</Tabs.Root>
</div>
