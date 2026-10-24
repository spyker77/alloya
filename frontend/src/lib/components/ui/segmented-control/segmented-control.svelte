<script lang="ts">
	import { cn } from '#lib/utils/index.js';
	import { revealHorizontally } from '#lib/utils/scroll.js';
	import type { IconComponent } from '#lib/types.js';

	interface Segment {
		id: string;
		label: string;
		icon?: IconComponent;
	}

	interface Props {
		segments: Segment[];
		value: string;
		onchange: (id: string) => void;
		disabled?: boolean;
		class?: string;
	}

	let { segments, value, onchange, disabled = false, class: className }: Props = $props();

	const activeIndex = $derived(
		Math.max(
			0,
			segments.findIndex((s) => s.id === value)
		)
	);

	let track: HTMLDivElement | undefined = $state();
	let viewport: HTMLDivElement | undefined = $state();
	let tabs: HTMLButtonElement[] = $state([]);
	let thumb = $state({ left: 0, width: 0 });

	function measure() {
		const active = tabs[activeIndex];
		if (!active) return;
		thumb = { left: active.offsetLeft, width: active.offsetWidth };
		if (viewport) revealHorizontally(viewport, active);
	}

	$effect(() => {
		void activeIndex;
		void segments.length;
		measure();
	});

	$effect(() => {
		if (!track || !viewport || typeof ResizeObserver === 'undefined') return;
		const observer = new ResizeObserver(measure);
		observer.observe(track);
		observer.observe(viewport);
		return () => observer.disconnect();
	});
</script>

<div
	bind:this={viewport}
	class={cn(
		'bg-card border-surface-border shadow-soft-sm scrollbar-hide overflow-x-auto rounded-full border p-1',
		disabled && 'opacity-50',
		className
	)}
	role="radiogroup"
>
	<div bind:this={track} class="relative flex w-max min-w-full">
		{#if thumb.width > 0}
			<div
				class="bg-primary duration-fast shadow-soft-sm pointer-events-none absolute inset-y-0 rounded-full transition-[left,width] [transition-timing-function:var(--ease-spring)]"
				style:left="{thumb.left}px"
				style:width="{thumb.width}px"
			></div>
		{/if}

		{#each segments as segment, index (segment.id)}
			<button
				bind:this={tabs[index]}
				type="button"
				role="radio"
				aria-checked={segment.id === value}
				aria-label={segment.label}
				{disabled}
				class={cn(
					'duration-fast relative z-10 flex min-w-max grow basis-0 items-center justify-center gap-1.5 rounded-full px-4 py-1.5 text-sm font-medium whitespace-nowrap transition-colors pointer-coarse:min-h-11',
					segment.id === value ? 'text-primary-foreground' : 'text-muted-foreground hover:text-foreground',
					disabled && 'pointer-events-none'
				)}
				onclick={() => onchange(segment.id)}
			>
				{#if segment.icon}
					{@const Icon = segment.icon}
					<Icon class="h-3.5 w-3.5 shrink-0" />
				{/if}
				<span>{segment.label}</span>
			</button>
		{/each}
	</div>
</div>
