<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { localizeHref, getLocale } from '$lib/i18n/runtime';
	import { pricingTierMessages } from '$lib/i18n/lookups.js';
	import { cn, formatCost } from '$lib/utils';
	import { PRICING_TIERS } from '$lib/data/pricing';
	import { CircleCheck, Gift } from 'lucide-svelte';
	import SegmentedControl from '$lib/components/ui/segmented-control/segmented-control.svelte';

	interface Props {
		isAnnual: boolean;
		ontoggle: (annual: boolean) => void;
	}

	let { isAnnual, ontoggle }: Props = $props();

	const locale = $derived(getLocale());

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

<!-- 3-col grid centers toggle; col 3 holds desktop badge or stays empty 1fr on mobile. -->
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

<!-- Tier cards -->
<div class="mx-auto mt-10 grid max-w-5xl grid-cols-1 gap-6 md:grid-cols-3">
	{#each PRICING_TIERS as tier (tier.key)}
		{@const price = isAnnual ? tier.yearlyPrice / 12 : tier.monthlyPrice}
		{@const msgs = pricingTierMessages(tier.key)}
		<div
			class={cn(
				'glass shadow-soft-lg relative flex flex-col rounded-2xl p-6 text-left transition-all duration-300 sm:p-8',
				tier.popular && 'glow-border'
			)}
		>
			<!-- Name & description -->
			<h3 class="text-foreground text-lg font-bold">{msgs?.name() ?? tier.key}</h3>
			<p class="text-muted-foreground mt-1 text-sm">{msgs?.desc() ?? ''}</p>

			<!-- Price -->
			<div class="mt-6">
				<span class="text-foreground text-4xl font-extrabold tracking-tight">
					{formatCost(price, 'RUB', 0)}
				</span>
				<span class="text-muted-foreground text-sm font-medium">
					{m.website_pricing_tier_per_month()}
				</span>
			</div>
			<!-- CTA -->
			<a
				href={localizeHref('/register')}
				class={cn(
					'mt-6 flex items-center justify-center rounded-xl px-6 py-3 text-sm font-semibold transition-colors',
					tier.popular
						? 'bg-primary text-primary-foreground hover:bg-primary/90'
						: 'bg-muted text-foreground hover:bg-muted/80'
				)}
			>
				{m.website_pricing_tier_cta()}
			</a>

			<!-- Key metrics -->
			<ul class="text-muted-foreground mt-6 space-y-3 text-sm">
				<li class="flex items-center gap-2">
					<CircleCheck class="text-success h-4 w-4 shrink-0" aria-hidden="true" />
					<span
						><strong class="text-foreground">{tier.includedMinutes.toLocaleString(locale)}</strong>
						{m.website_pricing_tier_included()}</span
					>
				</li>
				<li class="flex items-center gap-2">
					<CircleCheck class="text-success h-4 w-4 shrink-0" aria-hidden="true" />
					<span><strong class="text-foreground">{tier.overageRate} ₽</strong> {m.website_pricing_tier_overage()}</span>
				</li>
				<li class="flex items-center gap-2">
					<CircleCheck class="text-success h-4 w-4 shrink-0" aria-hidden="true" />
					{m.website_pricing_tier_feature_all()}
				</li>
			</ul>
		</div>
	{/each}
</div>
