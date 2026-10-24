<script lang="ts">
	import * as m from '#lib/i18n/messages-website.js';
	import { pricingTierMessages } from '#lib/i18n/lookups-website.js';
	import { cn, formatNumber, formatPriceMajor } from '#lib/utils/index.js';
	import { CircleCheck } from '@lucide/svelte';
	import type { Snippet } from 'svelte';
	import type { PricingTierKey } from '#lib/data/pricing.js';

	interface Props {
		tierKey: PricingTierKey;
		price: number;
		currency: string;
		includedMinutes: number;
		overageRatePerMinute: number;
		highlighted?: boolean;
		badge?: Snippet;
		action: Snippet;
	}

	let {
		tierKey,
		price,
		currency,
		includedMinutes,
		overageRatePerMinute,
		highlighted = false,
		badge,
		action
	}: Props = $props();

	const msgs = $derived(pricingTierMessages(tierKey));
</script>

<div
	class={cn(
		'surface shadow-soft-lg duration-slow @container relative flex min-w-0 flex-col rounded-2xl p-6 text-left transition-[box-shadow,border-color,opacity] sm:p-8',
		highlighted ? 'border-primary/40 border' : 'border-surface-border border'
	)}
>
	<div class="flex items-start justify-between gap-2">
		<h3 class="text-foreground text-lg font-bold">{msgs?.name() ?? tierKey}</h3>
		{#if badge}{@render badge()}{/if}
	</div>
	<p class="text-muted-foreground mt-1 text-sm">{msgs?.desc() ?? ''}</p>

	<div class="mt-6 flex items-baseline gap-2">
		<span class="text-foreground text-3xl font-extrabold tracking-tight @xs:text-4xl">
			{formatPriceMajor(price, currency)}
		</span>
		<span class="text-muted-foreground text-sm font-medium whitespace-nowrap">{m.website_pricing_tier_per_month()}</span
		>
	</div>

	<div class="mt-6">
		{@render action()}
	</div>

	<ul class="text-muted-foreground mt-6 space-y-3 text-sm">
		<li class="flex items-center gap-2">
			<CircleCheck class="text-success-700 h-4 w-4 shrink-0" aria-hidden="true" />
			<span>
				<strong class="text-foreground">{formatNumber(includedMinutes)}</strong>
				{m.website_pricing_tier_included()}
			</span>
		</li>
		<li class="flex items-center gap-2">
			<CircleCheck class="text-success-700 h-4 w-4 shrink-0" aria-hidden="true" />
			<span>
				<strong class="text-foreground">{formatPriceMajor(overageRatePerMinute, currency)}</strong>
				{m.website_pricing_tier_overage()}
			</span>
		</li>
		<li class="flex items-center gap-2">
			<CircleCheck class="text-success-700 h-4 w-4 shrink-0" aria-hidden="true" />
			{m.website_pricing_tier_feature_all()}
		</li>
	</ul>
</div>
