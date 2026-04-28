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
</script>

<Tabs.Root value={activeTab} onValueChange={onTabChange} activationMode="automatic">
	<Tabs.List
		class={cn(
			'border-border flex gap-1 border-b',
			hasIcons && '-mx-4 overflow-x-auto px-4 sm:mx-0 sm:flex-wrap sm:px-0',
			className
		)}
	>
		{#each visibleTabs as tab (tab.id)}
			<Tabs.Trigger
				value={tab.id}
				class={cn(
					'cursor-pointer border-b-2 px-4 text-sm font-medium whitespace-nowrap transition-colors',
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
