<script lang="ts">
	import * as m from '#lib/i18n/messages-website.js';
	import { formatCostMajor, formatNumber } from '#lib/utils/index.js';
	import { LOSS, computeMonthlyLoss, paybackClients, type VerticalLossConfig } from '#lib/data/loss-calculator.js';
	import Slider from '#lib/components/ui/slider/slider.svelte';
	import Section from './Section.svelte';
	import SectionHeading from './SectionHeading.svelte';
	import AnimatedNumber from './AnimatedNumber.svelte';

	interface Props {
		config: VerticalLossConfig;
	}

	let { config: cfg }: Props = $props();
	let missedPerMonth = $derived(cfg.missedPerMonth.default);
	let avgCheck = $derived(cfg.avgCheck.default);

	const loss = $derived(computeMonthlyLoss(missedPerMonth, avgCheck, cfg.bookingShare));
	const payback = $derived(paybackClients(avgCheck));
	const sharePct = $derived(Math.round(cfg.bookingShare * 100));
	const fmt = formatNumber;
	const fmtRub = (v: number) => formatCostMajor(v, 'RUB', 0);
</script>

<Section>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_losscalc_title()}{/snippet}
			{#snippet subtitle()}{m.website_losscalc_subtitle()}{/snippet}
		</SectionHeading>

		<div
			class="surface border-surface-border shadow-soft-lg @container mx-auto max-w-2xl rounded-3xl border p-6 sm:p-8"
		>
			<div class="grid grid-cols-1 gap-8 @md:grid-cols-2">
				<div>
					<div class="mb-4 text-center">
						<span class="text-foreground text-3xl font-extrabold tracking-tight tabular-nums @md:text-4xl">
							{missedPerMonth}
						</span>
						<p class="text-muted-foreground mt-1 text-sm font-medium">{m.website_losscalc_missed_label()}</p>
					</div>
					<Slider
						min={cfg.missedPerMonth.min}
						max={cfg.missedPerMonth.max}
						step={cfg.missedPerMonth.step}
						ariaLabel={m.website_losscalc_missed_label()}
						bind:value={missedPerMonth}
					/>
					<div class="text-muted-foreground mt-2 flex justify-between text-xs tabular-nums">
						<span>{cfg.missedPerMonth.min}</span>
						<span>{cfg.missedPerMonth.max}</span>
					</div>
				</div>

				<div>
					<div class="mb-4 text-center">
						<span class="text-foreground text-3xl font-extrabold tracking-tight tabular-nums @md:text-4xl">
							{fmtRub(avgCheck)}
						</span>
						<p class="text-muted-foreground mt-1 text-sm font-medium">{m.website_losscalc_check_label()}</p>
					</div>
					<Slider
						min={cfg.avgCheck.min}
						max={cfg.avgCheck.max}
						step={cfg.avgCheck.step}
						ariaLabel={m.website_losscalc_check_label()}
						formatValue={fmtRub}
						bind:value={avgCheck}
					/>
					<div class="text-muted-foreground mt-2 flex justify-between text-xs tabular-nums">
						<span>{fmtRub(cfg.avgCheck.min)}</span>
						<span>{fmtRub(cfg.avgCheck.max)}</span>
					</div>
				</div>
			</div>

			<div aria-live="polite" aria-atomic="true">
				<div class="mt-10 text-center">
					<p class="text-muted-foreground text-sm font-medium">{m.website_losscalc_loss_label()}</p>
					<p
						class="text-foreground mt-2 flex flex-wrap justify-center gap-x-2 text-2xl font-extrabold tracking-tight tabular-nums @md:text-3xl"
					>
						<span class="whitespace-nowrap"><AnimatedNumber value={loss.low} format={fmt} /></span>
						<span class="whitespace-nowrap">– <AnimatedNumber value={loss.high} format={fmt} /></span>
					</p>
					<p class="text-muted-foreground mt-1 text-xs">{m.website_losscalc_per_month()}</p>
				</div>

				<div class="my-8 flex items-center gap-3">
					<div class="border-border flex-1 border-t"></div>
					<span class="text-muted-foreground text-center text-sm font-medium">
						{m.website_losscalc_anchor_prefix()}
						<span class="text-foreground whitespace-nowrap tabular-nums"
							>{fmtRub(LOSS.ANCHOR_PRICE)} {m.website_pricing_calc_per_month()}</span
						>
					</span>
					<div class="border-border flex-1 border-t"></div>
				</div>

				<div class="text-center">
					<p class="text-muted-foreground text-sm font-medium">{m.website_losscalc_payback_lead()}</p>
					<p class="text-primary mt-1 text-2xl font-extrabold tracking-tight tabular-nums @md:text-3xl">
						{payback}
					</p>
					<p class="text-foreground mt-1 text-sm font-medium">
						{m.website_losscalc_payback_unit({ clients: payback })}
					</p>
				</div>
			</div>
		</div>

		<p class="text-muted-foreground mx-auto mt-8 max-w-xl text-center text-sm">
			{m.website_losscalc_footer({ sharePct, lowerByPct: Math.round((1 - LOSS.BAND_LOW) * 100) })}
		</p>
	</div>
</Section>
