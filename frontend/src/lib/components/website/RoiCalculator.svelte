<script lang="ts">
	import * as m from '#lib/i18n/messages-website.js';
	import { getLocale } from '#lib/i18n/runtime.js';
	import { pricingTierMessages } from '#lib/i18n/lookups-website.js';
	import { formatCostMajor } from '#lib/utils/index.js';
	import {
		PRICING_TIERS,
		ROI,
		SLIDER,
		computeMonthlyMinutes,
		findBestTier,
		computeEmployeeCost
	} from '#lib/data/pricing.js';
	import Slider from '#lib/components/ui/slider/slider.svelte';
	import Section from './Section.svelte';
	import SectionHeading from './SectionHeading.svelte';
	import AnimatedNumber from './AnimatedNumber.svelte';

	let callsPerDay = $state(SLIDER.CALLS_DEFAULT);
	let avgDuration = $state(SLIDER.DURATION_DEFAULT);

	const locale = $derived(getLocale());
	const monthlyMinutes = $derived(computeMonthlyMinutes(callsPerDay, avgDuration));
	const best = $derived(findBestTier(monthlyMinutes));
	const employeeCost = $derived(computeEmployeeCost(callsPerDay, avgDuration));
	const savings = $derived(employeeCost - best.cost);
	const savingsPercent = $derived(employeeCost > 0 ? Math.round((savings / employeeCost) * 100) : 0);
	const bestTierName = $derived(pricingTierMessages(PRICING_TIERS[best.index].key)?.name() ?? '');
	const fmtRub = (v: number) => formatCostMajor(v, 'RUB', 0);
	const fmtMinutes = (v: number) => `${v} ${m.website_pricing_calc_min_short()}`;
</script>

<Section>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_pricing_examples_title()}{/snippet}
			{#snippet subtitle()}{m.website_pricing_examples_subtitle()}{/snippet}
		</SectionHeading>

		<div
			class="surface border-surface-border shadow-soft-lg @container mx-auto max-w-2xl rounded-3xl border p-6 sm:p-8"
		>
			<div class="grid grid-cols-1 gap-8 @md:grid-cols-2">
				<div>
					<div class="mb-4 text-center">
						<span class="text-foreground text-3xl font-extrabold tracking-tight tabular-nums @md:text-4xl">
							{callsPerDay}
						</span>
						<p class="text-muted-foreground mt-1 text-sm font-medium">
							{m.website_pricing_calc_calls_per_day()}
						</p>
					</div>
					<Slider
						min={SLIDER.CALLS_MIN}
						max={SLIDER.CALLS_MAX}
						step={SLIDER.CALLS_STEP}
						ariaLabel={m.website_pricing_calc_calls_per_day()}
						bind:value={callsPerDay}
					/>
					<div class="text-muted-foreground mt-2 flex justify-between text-xs">
						<span>{SLIDER.CALLS_MIN}</span>
						<span>{SLIDER.CALLS_MAX}</span>
					</div>
				</div>

				<div>
					<div class="mb-4 text-center">
						<span class="text-foreground text-3xl font-extrabold tracking-tight tabular-nums @md:text-4xl">
							{avgDuration}
						</span>
						<span class="text-muted-foreground ml-1 text-lg font-medium">
							{m.website_pricing_calc_min_short()}
						</span>
						<p class="text-muted-foreground mt-1 text-sm font-medium">
							{m.website_pricing_calc_avg_duration()}
						</p>
					</div>
					<Slider
						min={SLIDER.DURATION_MIN}
						max={SLIDER.DURATION_MAX}
						step={SLIDER.DURATION_STEP}
						ariaLabel={m.website_pricing_calc_avg_duration()}
						formatValue={fmtMinutes}
						bind:value={avgDuration}
					/>
					<div class="text-muted-foreground mt-2 flex justify-between text-xs">
						<span>{SLIDER.DURATION_MIN} {m.website_pricing_calc_min_short()}</span>
						<span>{SLIDER.DURATION_MAX} {m.website_pricing_calc_min_short()}</span>
					</div>
				</div>
			</div>

			<div class="my-8 flex items-center gap-3">
				<div class="border-border flex-1 border-t"></div>
				<span class="text-muted-foreground text-center text-sm font-medium tabular-nums">
					~{monthlyMinutes.toLocaleString(locale)}
					{m.website_pricing_calc_monthly_volume()}
				</span>
				<div class="border-border flex-1 border-t"></div>
			</div>

			<div class="grid grid-cols-1 gap-6 @xl:grid-cols-3" aria-live="polite" aria-atomic="true">
				<div class="text-center">
					<p class="text-muted-foreground text-sm font-medium">
						{m.website_pricing_calc_ai_cost()}
					</p>
					<p class="text-primary mt-1 text-2xl font-bold tracking-tight tabular-nums @md:text-3xl">
						<AnimatedNumber value={best.cost} format={fmtRub} />
					</p>
					<p class="text-muted-foreground mt-1 text-xs">
						{bestTierName}
						{m.website_pricing_calc_per_month()}
					</p>
				</div>

				<div class="text-center">
					<p class="text-muted-foreground text-sm font-medium">
						{m.website_pricing_calc_employee_cost()}
					</p>
					<p class="text-foreground mt-1 text-2xl font-bold tracking-tight tabular-nums @md:text-3xl">
						<AnimatedNumber value={employeeCost} format={fmtRub} />
					</p>
					<p class="text-muted-foreground mt-1 text-xs">
						{m.website_pricing_calc_per_month()}
					</p>
				</div>

				<div class="text-center">
					<p class="text-muted-foreground text-sm font-medium">
						{savings >= 0 ? m.website_pricing_calc_savings() : m.website_pricing_calc_extra_cost()}
					</p>
					<p
						class="mt-1 text-2xl font-extrabold tracking-tight tabular-nums @md:text-3xl"
						class:text-primary={savings >= 0}
						class:text-foreground={savings < 0}
					>
						<AnimatedNumber value={Math.abs(savings)} format={fmtRub} />
					</p>
					{#if savingsPercent > 0}
						<p class="text-success-700 mt-1 text-sm font-semibold">
							−{savingsPercent}%
						</p>
					{/if}
				</div>
			</div>
		</div>

		<p class="text-muted-foreground mx-auto mt-8 max-w-xl text-center text-sm">
			{m.website_pricing_examples_footer({
				days: ROI.WORKING_DAYS,
				hours: ROI.HOURS_PER_DAY,
				hourlyCost: fmtRub(ROI.EMPLOYEE_HOURLY_RATE),
				callHours: ROI.PRODUCTIVE_CALL_HOURS
			})}
		</p>
	</div>
</Section>
