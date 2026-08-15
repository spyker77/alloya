<script lang="ts">
	import { cn } from '$lib/utils';
	import type { IconComponent } from '$lib/types';

	interface Step {
		icon: IconComponent;
		title: () => string;
		description: () => string;
		color: string; // bg-arc-* token
	}

	interface Props {
		steps: readonly Step[];
		layout?: 'three' | 'four';
		class?: string;
	}

	let { steps, layout = 'three', class: className }: Props = $props();

	let sectionEl = $state<HTMLElement | undefined>(undefined);
	let scrollProgress = $state(0);

	// Even thresholds across N-1 segments — first step active at start, last at end.
	const stepThresholds = $derived(steps.map((_, i) => (steps.length === 1 ? 0 : i / (steps.length - 1))));

	function getStepActive(index: number): boolean {
		return scrollProgress >= stepThresholds[index];
	}

	function getLineProgress(segmentIndex: number, totalSegments: number): number {
		const start = segmentIndex / totalSegments;
		const end = (segmentIndex + 1) / totalSegments;
		if (scrollProgress <= start) return 0;
		if (scrollProgress >= end) return 1;
		return (scrollProgress - start) / (end - start);
	}

	let scrollTicking = false;

	$effect(() => {
		if (!sectionEl) return;

		function handleScroll() {
			if (scrollTicking) return;
			scrollTicking = true;
			requestAnimationFrame(() => {
				if (!sectionEl) {
					scrollTicking = false;
					return;
				}
				const rect = sectionEl.getBoundingClientRect();
				const viewH = window.innerHeight;
				const start = viewH * 0.8;
				const end = viewH * 0.2;

				if (rect.top >= start) {
					scrollProgress = 0;
				} else if (rect.top <= end) {
					scrollProgress = 1;
				} else {
					scrollProgress = (start - rect.top) / (start - end);
				}
				scrollTicking = false;
			});
		}

		handleScroll();
		window.addEventListener('scroll', handleScroll, { passive: true });
		return () => window.removeEventListener('scroll', handleScroll);
	});

	const lineBreakpoint = $derived(layout === 'four' ? 'lg:block' : 'sm:block');
	const gridClasses = $derived(
		layout === 'four'
			? 'grid grid-cols-1 gap-8 sm:grid-cols-2 lg:grid-cols-4 lg:gap-6'
			: 'grid grid-cols-1 gap-8 sm:grid-cols-3 lg:gap-6'
	);
</script>

<div bind:this={sectionEl} class={cn(gridClasses, className)}>
	{#each steps as step, i (i)}
		{@const isActive = getStepActive(i)}
		<div class="group relative text-center">
			<div class="mb-6 flex flex-col items-center">
				{#if i < steps.length - 1}
					<div class={cn('absolute top-8 left-[calc(50%+2rem)] hidden h-0.5 w-[calc(100%-4rem)]', lineBreakpoint)}>
						<div class="border-border absolute inset-0 border-t-2 border-dashed"></div>
						<div
							class="bg-primary duration-slow absolute inset-y-0 left-0 h-0.5 w-full origin-left rounded-full transition-transform ease-out"
							style:transform="scaleX({getLineProgress(i, steps.length - 1)})"
						></div>
					</div>
				{/if}

				<div
					class={cn(
						'shadow-soft duration-slow relative flex h-16 w-16 items-center justify-center rounded-2xl transition-colors',
						isActive ? step.color : 'bg-muted border-border border'
					)}
				>
					<step.icon
						class={cn('duration-slow h-7 w-7 transition-colors', isActive ? 'text-white' : 'text-muted-foreground')}
						aria-hidden="true"
					/>
					{#if isActive}
						<div
							class="glow-primary-ring duration-slow absolute inset-0 rounded-2xl opacity-0 transition-opacity"
							class:opacity-40={isActive}
						></div>
					{/if}
					<div
						class={cn(
							'duration-slow shadow-soft-sm absolute -right-2 -bottom-2 flex h-6 w-6 items-center justify-center rounded-full border text-xs font-bold transition-[border-color,background-color,color,box-shadow]',
							isActive
								? 'border-primary/40 bg-background text-primary animate-lifecycle-pop shadow-soft'
								: 'bg-background border-border text-muted-foreground'
						)}
					>
						{i + 1}
					</div>
				</div>
			</div>

			<h3
				class={cn(
					'duration-slow mb-2 text-lg font-semibold transition-colors',
					isActive ? 'text-foreground' : 'text-muted-foreground'
				)}
			>
				{step.title()}
			</h3>
			<p class="text-muted-foreground mx-auto max-w-xs text-sm leading-relaxed">
				{step.description()}
			</p>
		</div>
	{/each}
</div>
