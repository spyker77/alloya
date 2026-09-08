<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mWebsite from '$lib/i18n/messages-website';
	const m = { ...mShared, ...mWebsite };

	import { PRICING_TIERS } from '$lib/data/pricing';
	import { REGION } from '$lib/region';
	import { Button } from '$lib/components/ui/button';
	import TierCard from './TierCard.svelte';
</script>

<div class="mx-auto grid max-w-5xl grid-cols-[repeat(auto-fit,minmax(min(100%,19rem),1fr))] gap-6">
	{#each PRICING_TIERS as tier (tier.key)}
		<TierCard
			tierKey={tier.key}
			price={tier.monthlyPrice}
			currency={REGION.DEFAULT_CURRENCY}
			includedMinutes={tier.includedMinutes}
			overageRatePerMinute={tier.overageRate}
			highlighted={tier.popular}
		>
			{#snippet action()}
				<Button href="/register" variant={tier.popular ? 'default' : 'secondary'} size="lg" class="w-full px-8">
					{m.website_pricing_tier_cta()}
				</Button>
			{/snippet}
		</TierCard>
	{/each}
</div>
