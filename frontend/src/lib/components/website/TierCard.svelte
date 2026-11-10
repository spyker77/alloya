<script lang="ts">
	import * as m from '#lib/i18n/messages-website.js';
	import { pricingTierMessages } from '#lib/i18n/lookups-website.js';
	import { cn, formatNumber, formatPriceMajor } from '#lib/utils/index.js';
	import { CircleCheck, CircleHelp } from '@lucide/svelte';
	import { Popover } from 'bits-ui';
	import type { Snippet } from 'svelte';
	import { ROI, type PricingTierKey } from '#lib/data/pricing.js';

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
	const ESTIMATE_MINUTES = 2;
	const dailyCalls = $derived(includedMinutes / (ESTIMATE_MINUTES * ROI.WORKING_DAYS));
	const roundedDailyCalls = $derived(dailyCalls < 10 ? Math.floor(dailyCalls) : Math.floor(dailyCalls / 10) * 10);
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
	<Popover.Root>
		<Popover.Trigger
			class="text-muted-foreground hover:text-foreground duration-fast mt-1 inline-flex cursor-pointer items-center gap-1.5 self-start rounded-sm text-left text-sm transition-colors pointer-coarse:min-h-11"
		>
			{m.website_pricing_tier_estimate({ calls: formatNumber(roundedDailyCalls) })}
			<CircleHelp class="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
		</Popover.Trigger>
		<Popover.Portal>
			<Popover.Content
				aria-label={m.website_pricing_tier_estimate_label()}
				sideOffset={6}
				collisionPadding={16}
				class="glass text-popover-foreground border-border shadow-soft-lg z-(--z-floating) w-72 max-w-[calc(100vw-2rem)] rounded-xl border p-4 text-sm leading-relaxed"
			>
				{m.website_pricing_tier_estimate_description({ minutes: ESTIMATE_MINUTES, days: ROI.WORKING_DAYS })}
			</Popover.Content>
		</Popover.Portal>
	</Popover.Root>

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
