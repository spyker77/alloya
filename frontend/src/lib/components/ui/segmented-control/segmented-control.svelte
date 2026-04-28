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
	class={cn('border-border bg-muted/50 rounded-lg border p-1', disabled && 'opacity-50', className)}
	role="radiogroup"
>
	<div class="relative grid" style:grid-template-columns="repeat({segments.length}, 1fr)">
		<!-- Sliding background indicator -->
		<div
			class="bg-primary pointer-events-none absolute inset-y-0 rounded-md shadow-sm transition-transform duration-200 [transition-timing-function:var(--ease-spring)]"
			style:width="{100 / segments.length}%"
			style:transform="translateX({activeIndex * 100}%)"
		></div>

		{#each segments as segment (segment.id)}
			<button
				type="button"
				role="radio"
				aria-checked={segment.id === value}
				{disabled}
				class={cn(
					'relative z-10 flex items-center justify-center gap-1.5 rounded-md px-4 py-1.5 text-sm font-medium transition-colors duration-150',
					segment.id === value ? 'text-primary-foreground' : 'text-muted-foreground hover:text-foreground',
					disabled && 'pointer-events-none'
				)}
				onclick={() => onchange(segment.id)}
			>
				{#if segment.icon}
					{@const Icon = segment.icon}
					<Icon class="h-3.5 w-3.5" />
				{/if}
				<span>{segment.label}</span>
			</button>
		{/each}
	</div>
</div>
