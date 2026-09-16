<script lang="ts">
	import { cn } from '$lib/utils';
	import type { IconComponent } from '$lib/types';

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
</script>

<div
	class={cn('bg-card border-surface-border shadow-soft-sm rounded-lg border p-1', disabled && 'opacity-50', className)}
	role="radiogroup"
>
	<div class="relative grid" style:grid-template-columns="repeat({segments.length}, minmax(0, 1fr))">
		<div
			class="bg-primary duration-fast shadow-soft-sm pointer-events-none absolute inset-y-0 rounded-md transition-transform [transition-timing-function:var(--ease-spring)]"
			style:width="{100 / segments.length}%"
			style:transform="translateX({activeIndex * 100}%)"
		></div>

		{#each segments as segment (segment.id)}
			<button
				type="button"
				role="radio"
				aria-checked={segment.id === value}
				aria-label={segment.label}
				{disabled}
				class={cn(
					'duration-fast relative z-10 flex items-center justify-center gap-1.5 rounded-md px-4 py-1.5 text-sm font-medium transition-colors pointer-coarse:min-h-11',
					segment.id === value ? 'text-primary-foreground' : 'text-muted-foreground hover:text-foreground',
					disabled && 'pointer-events-none'
				)}
				onclick={() => onchange(segment.id)}
			>
				{#if segment.icon}
					{@const Icon = segment.icon}
					<Icon class="h-3.5 w-3.5 shrink-0" />
				{/if}
				<span class="text-pretty break-words hyphens-auto">{segment.label}</span>
			</button>
		{/each}
	</div>
</div>
