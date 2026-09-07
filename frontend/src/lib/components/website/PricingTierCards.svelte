<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mWebsite from '$lib/i18n/messages-website';
	const m = { ...mShared, ...mWebsite };

	import { PRICING_TIERS } from '$lib/data/pricing';
	import { REGION } from '$lib/region';
	import { formatPriceMajor, monthlyEquivalentMajor } from '$lib/utils';
	import { SavingsBadge } from '$lib/components/ui/savings-badge';
	import { Button } from '$lib/components/ui/button';
	import SegmentedControl from '$lib/components/ui/segmented-control/segmented-control.svelte';
	import TierCard from './TierCard.svelte';

	interface Props {
		isAnnual: boolean;
		ontoggle: (annual: boolean) => void;
	}

	let { isAnnual, ontoggle }: Props = $props();

	const billingSegments = $derived([
		{ id: 'monthly', label: m.website_pricing_toggle_monthly() },
		{ id: 'yearly', label: m.website_pricing_toggle_annual() }
	]);
</script>

<div class="flex flex-col items-center gap-3">
	<div class="grid w-full max-w-2xl grid-cols-1 items-center gap-3 sm:grid-cols-[1fr_auto_1fr]">
		<SegmentedControl
			class="sm:col-start-2"
			segments={billingSegments}
			value={isAnnual ? 'yearly' : 'monthly'}
			onchange={(id) => ontoggle(id === 'yearly')}
		/>
		<SavingsBadge
			text={m.website_pricing_tier_annual_note({ form: 'short' })}
			class="hidden justify-self-start sm:inline-flex"
		/>
	</div>
	<SavingsBadge text={m.website_pricing_tier_annual_note({ form: 'full' })} class="flex sm:hidden" />
</div>

<div class="mx-auto mt-10 grid max-w-5xl grid-cols-[repeat(auto-fit,minmax(min(100%,19rem),1fr))] gap-6">
	{#each PRICING_TIERS as tier (tier.key)}
		<TierCard
			tierKey={tier.key}
			price={isAnnual ? monthlyEquivalentMajor(tier.yearlyPrice) : tier.monthlyPrice}
			currency={REGION.DEFAULT_CURRENCY}
			includedMinutes={tier.includedMinutes}
			overageRatePerMinute={tier.overageRate}
			highlighted={tier.popular}
		>
			{#snippet action()}
				{#if isAnnual}
					<p class="text-muted-foreground mb-3 text-center text-xs">
						{m.website_pricing_tier_annual_total({
							amount: formatPriceMajor(tier.yearlyPrice, REGION.DEFAULT_CURRENCY)
						})}
					</p>
				{/if}
				<Button href="/register" variant={tier.popular ? 'default' : 'secondary'} size="lg" class="w-full px-8">
					{m.website_pricing_tier_cta()}
				</Button>
			{/snippet}
		</TierCard>
	{/each}
</div>
