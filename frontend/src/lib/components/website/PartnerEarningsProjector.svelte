<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import { cn, formatCostMajor } from '$lib/utils';
	import Slider from '$lib/components/ui/slider/slider.svelte';
	import { countUp } from '$lib/utils/count-up.svelte';
	import {
		PARTNER_TIERS,
		PARTNER_PROJECTOR_RANGE as RANGE,
		qualifiedTierKey,
		STARTER_BONUS_PCT,
		STARTER_BONUS_MONTHS
	} from '$lib/data/partner-tiers';

	const TIER_NAMES = {
		consultant: m.website_partners_track_consultant_name,
		integrator: m.website_partners_track_integrator_name,
		strategist: m.website_partners_track_strategist_name
	} as const;

	let clients = $state<number>(RANGE.CLIENTS_DEFAULT);
	let arpu = $state<number>(RANGE.ARPU_DEFAULT);

	const monthlyInflow = $derived(clients * arpu);
	const qualifiedKey = $derived(qualifiedTierKey(monthlyInflow));
	const inflowAnim = countUp(() => monthlyInflow);
	const tierAnim = PARTNER_TIERS.map((tier) => countUp(() => monthlyInflow * tier.share));
	const fmtRub = $derived((v: number) => formatCostMajor(v, 'RUB', 0));
</script>

<div class="surface border-surface-border shadow-soft-lg mx-auto max-w-3xl rounded-3xl border p-8 sm:p-12">
	<div class="grid grid-cols-1 gap-8 sm:grid-cols-2">
		<div>
			<div class="mb-4 text-center">
				<span
					class="text-foreground inline-block min-w-[3ch] text-3xl font-extrabold tracking-tight tabular-nums sm:text-4xl"
				>
					{clients}
				</span>
				<p class="text-muted-foreground mt-1 text-sm font-medium">
					{m.website_partners_projector_clients_label()}
				</p>
			</div>
			<Slider
				min={RANGE.CLIENTS_MIN}
				max={RANGE.CLIENTS_MAX}
				step={RANGE.CLIENTS_STEP}
				ariaLabel={m.website_partners_projector_clients_label()}
				bind:value={clients}
			/>
			<div class="text-muted-foreground mt-2 flex justify-between text-xs tabular-nums">
				<span>{RANGE.CLIENTS_MIN}</span>
				<span>{RANGE.CLIENTS_MAX}</span>
			</div>
		</div>

		<div>
			<div class="mb-4 text-center">
				<span
					class="text-foreground inline-block min-w-[8ch] text-3xl font-extrabold tracking-tight tabular-nums sm:text-4xl"
				>
					{fmtRub(arpu)}
				</span>
				<p class="text-muted-foreground mt-1 text-sm font-medium">
					{m.website_partners_projector_arpu_label()}
				</p>
			</div>
			<Slider
				min={RANGE.ARPU_MIN}
				max={RANGE.ARPU_MAX}
				step={RANGE.ARPU_STEP}
				ariaLabel={m.website_partners_projector_arpu_label()}
				formatValue={fmtRub}
				bind:value={arpu}
			/>
			<div class="text-muted-foreground mt-2 flex justify-between text-xs tabular-nums">
				<span>{fmtRub(RANGE.ARPU_MIN)}</span>
				<span>{fmtRub(RANGE.ARPU_MAX)}</span>
			</div>
		</div>
	</div>

	<div aria-live="polite" aria-atomic="true">
		<div class="my-8 flex items-center gap-3">
			<div class="border-border flex-1 border-t"></div>
			<span class="text-muted-foreground text-sm font-medium tabular-nums">
				{m.website_partners_projector_monthly_inflow()}: {fmtRub(inflowAnim.value)}
			</span>
			<div class="border-border flex-1 border-t"></div>
		</div>

		<div class="grid grid-cols-1 gap-4 sm:grid-cols-3">
			{#each PARTNER_TIERS as tier, i (tier.key)}
				{@const monthly = tierAnim[i].value}
				{@const yearly = monthly * 12}
				{@const qualified = monthlyInflow >= tier.threshold}
				{@const featured = tier.key === qualifiedKey}
				<div
					class={cn(
						'bg-card/50 shadow-soft duration-slow relative flex flex-col rounded-2xl p-5 transition-[box-shadow,border-color,opacity]',
						featured && 'glow-border',
						!qualified && 'opacity-60'
					)}
				>
					<div class="mb-3 flex items-center gap-2">
						<span class={cn('h-2 w-2 shrink-0 rounded-full', tier.color)} aria-hidden="true"></span>
						<h3 class="text-foreground text-sm font-semibold">{TIER_NAMES[tier.key]()}</h3>
						<span class="text-muted-foreground ml-auto text-xs font-medium tabular-nums">
							{Math.round(tier.share * 100)}%
						</span>
					</div>
					<p
						class={cn(
							'text-2xl font-extrabold tracking-tight tabular-nums sm:text-3xl',
							featured ? 'text-primary' : 'text-foreground'
						)}
					>
						{fmtRub(monthly)}
					</p>
					<p class="text-muted-foreground mt-0.5 text-xs">
						{m.website_partners_projector_per_month()}
					</p>
					<p class="text-muted-foreground mt-3 text-sm font-semibold tabular-nums">
						{fmtRub(yearly)}
					</p>
					<p class="text-muted-foreground/70 text-xs">
						{m.website_partners_projector_per_year()}
					</p>
					{#if !qualified}
						<p class="text-muted-foreground mt-3 text-xs font-medium tabular-nums">
							{m.website_partners_projector_locked_hint({ amount: fmtRub(tier.threshold - monthlyInflow) })}
						</p>
					{:else if tier.key === qualifiedKey && qualifiedKey !== 'strategist'}
						<p class="text-primary/80 mt-3 text-xs font-medium tabular-nums">
							{m.website_partners_projector_starter_bonus_hint({
								amount: fmtRub(monthlyInflow * STARTER_BONUS_PCT * STARTER_BONUS_MONTHS)
							})}
						</p>
					{/if}
				</div>
			{/each}
		</div>
	</div>
</div>
