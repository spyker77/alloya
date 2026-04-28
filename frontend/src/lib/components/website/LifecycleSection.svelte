<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { lifecycleStepMessages } from '$lib/i18n/lookups.js';
	import { cn } from '$lib/utils';
	import { UserPlus, Rocket, Activity, TrendingUp } from 'lucide-svelte';
	import SectionHeading from './SectionHeading.svelte';

	const steps = [
		{ icon: UserPlus, key: 'configure', color: 'bg-arc-1' },
		{ icon: Rocket, key: 'deploy', color: 'bg-arc-2' },
		{ icon: Activity, key: 'monitor', color: 'bg-arc-3' },
		{ icon: TrendingUp, key: 'optimize', color: 'bg-arc-4' }
	];

	/* ── Draw-on-scroll state ── */
	let sectionEl: HTMLElement | undefined = $state();
	let scrollProgress = $state(0);

	// Each step activates at 25% intervals (0%, 33%, 66%, 100%)
	const stepThresholds = [0, 0.33, 0.66, 1.0];

	function getStepActive(index: number): boolean {
		return scrollProgress >= stepThresholds[index];
	}

	// Line progress between steps: 3 segments, each fills over its range
	function getLineProgress(segmentIndex: number): number {
		const start = stepThresholds[segmentIndex];
		const end = stepThresholds[segmentIndex + 1];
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

		// Initial check
		handleScroll();

		window.addEventListener('scroll', handleScroll, { passive: true });
		return () => window.removeEventListener('scroll', handleScroll);
	});
</script>

<section bind:this={sectionEl} class="py-20 sm:py-28 lg:py-32">
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_lifecycle_title()}{/snippet}
			{#snippet subtitle()}{m.website_lifecycle_subtitle()}{/snippet}
		</SectionHeading>

		<!-- Steps Grid -->
		<div class="grid grid-cols-1 gap-8 sm:grid-cols-2 lg:grid-cols-4 lg:gap-6">
			{#each steps as step, i (step.key)}
				{@const isActive = getStepActive(i)}
				<div class="group relative text-center">
					<!-- Step number & connector line (desktop) -->
					<div class="mb-6 flex flex-col items-center">
						<!-- Animated connector line (not on last item, desktop only) -->
						{#if i < steps.length - 1}
							<div class="absolute top-8 left-[calc(50%+2rem)] hidden h-0.5 w-[calc(100%-4rem)] lg:block">
								<!-- Background dashed line -->
								<div class="border-border/50 absolute inset-0 border-t-2 border-dashed"></div>
								<!-- Animated gradient fill line -->
								<div
									class="bg-primary absolute inset-y-0 left-0 h-0.5 w-full origin-left rounded-full transition-transform duration-300 ease-out"
									style:transform="scaleX({getLineProgress(i)})"
								></div>
							</div>
						{/if}

						<!-- Icon circle with step number -->
						<div
							class={cn(
								'shadow-soft relative flex h-16 w-16 items-center justify-center rounded-2xl transition-colors duration-300',
								isActive ? step.color : 'bg-muted border-border border'
							)}
						>
							<step.icon
								class={cn('h-7 w-7 transition-colors duration-300', isActive ? 'text-white' : 'text-muted-foreground')}
								aria-hidden="true"
							/>
							<!-- Glow effect when active -->
							{#if isActive}
								<div
									class="glow-primary-ring absolute inset-0 rounded-2xl opacity-0 transition-opacity duration-300"
									class:opacity-40={isActive}
								></div>
							{/if}
							<!-- Step number badge (bottom-right corner) -->
							<div
								class={cn(
									'absolute -right-2 -bottom-2 flex h-6 w-6 items-center justify-center rounded-full border text-xs font-bold shadow-sm transition-all duration-300',
									isActive
										? 'border-primary/40 bg-background text-primary animate-lifecycle-pop shadow-md'
										: 'bg-background border-border text-muted-foreground'
								)}
							>
								{i + 1}
							</div>
						</div>
					</div>

					<!-- Text -->
					<h3
						class={cn(
							'mb-2 text-lg font-semibold transition-colors duration-300',
							isActive ? 'text-foreground' : 'text-muted-foreground'
						)}
					>
						{lifecycleStepMessages(step.key)?.title()}
					</h3>
					<p class="text-muted-foreground mx-auto max-w-xs text-sm leading-relaxed">
						{lifecycleStepMessages(step.key)?.description()}
					</p>
				</div>
			{/each}
		</div>
	</div>
</section>
