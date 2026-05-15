<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mWebsite from '$lib/i18n/messages-website';
	const m = { ...mShared, ...mWebsite };
	import { localizeHref } from '$lib/i18n/runtime';
	import { cn } from '$lib/utils';
	import { PRICING_TIERS } from '$lib/data/pricing';
	import { REGION } from '$lib/region';
	import { Gift } from 'lucide-svelte';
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

{#snippet savingsBadge(text: string, layout: string)}
	<span class={cn('text-success items-center gap-1.5 text-sm font-medium whitespace-nowrap', layout)}>
		<Gift class="h-4 w-4" aria-hidden="true" />
		<span>{text}</span>
	</span>
{/snippet}

<div class="mt-10 flex flex-col items-center gap-3">
	<div class="grid w-full max-w-2xl grid-cols-[1fr_auto_1fr] items-center gap-3">
		<div aria-hidden="true"></div>
		<SegmentedControl
			segments={billingSegments}
			value={isAnnual ? 'yearly' : 'monthly'}
			onchange={(id) => ontoggle(id === 'yearly')}
		/>
		{@render savingsBadge(
			m.website_pricing_tier_annual_note({ form: 'short' }),
			'hidden justify-self-start sm:inline-flex'
		)}
	</div>
	{@render savingsBadge(m.website_pricing_tier_annual_note({ form: 'full' }), 'flex sm:hidden')}
</div>

<div class="mx-auto mt-10 grid max-w-5xl grid-cols-1 gap-6 md:grid-cols-3">
	{#each PRICING_TIERS as tier (tier.key)}
		<TierCard
			tierKey={tier.key}
			price={isAnnual ? tier.yearlyPrice / 12 : tier.monthlyPrice}
			currency={REGION.DEFAULT_CURRENCY}
			includedMinutes={tier.includedMinutes}
			overageRatePerMinute={tier.overageRate}
			highlighted={tier.popular}
		>
			{#snippet action()}
				<a
					href={localizeHref('/register')}
					class={cn(
						'flex items-center justify-center rounded-xl px-6 py-3 text-sm font-semibold transition-colors',
						tier.popular
							? 'bg-primary text-primary-foreground hover:bg-primary/90'
							: 'bg-muted text-foreground hover:bg-muted/80'
					)}
				>
					{m.website_pricing_tier_cta()}
				</a>
			{/snippet}
		</TierCard>
	{/each}
</div>
