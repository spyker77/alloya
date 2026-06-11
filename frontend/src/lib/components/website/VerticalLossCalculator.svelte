<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import { localizeHref } from '$lib/i18n/runtime';
	import { formatNumber } from '$lib/utils';
	import { LOSS, computeMonthlyLoss, paybackClients } from '$lib/data/loss-calculator';
	import type { IndustryVertical } from '$lib/data/industry-verticals';
	import Slider from '$lib/components/ui/slider/slider.svelte';
	import { Button } from '$lib/components/ui/button';
	import Section from './Section.svelte';
	import SectionHeading from './SectionHeading.svelte';
	import { countUp } from './count-up.svelte';

	interface Props {
		vertical: IndustryVertical;
	}

	let { vertical }: Props = $props();

	const cfg = $derived(vertical.lossCalc);
	let missedPerWeek = $state(0);
	let avgCheck = $state(0);

	$effect.pre(() => {
		missedPerWeek = cfg.missedPerWeek.default;
		avgCheck = cfg.avgCheck.default;
	});

	const loss = $derived(computeMonthlyLoss(missedPerWeek, avgCheck, cfg.bookingShare));
	const payback = $derived(paybackClients(avgCheck));
	const sharePct = $derived(Math.round(cfg.bookingShare * 100));
	const lossLow = countUp(() => loss.low);
	const lossHigh = countUp(() => loss.high);
	const paybackAnim = countUp(() => payback);
	const fmt = formatNumber;
	const checkValueText = (v: number) => `${formatNumber(v)} ₽`;
</script>

<Section>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_losscalc_title()}{/snippet}
			{#snippet subtitle()}{m.website_losscalc_subtitle()}{/snippet}
		</SectionHeading>

		<div class="glass shadow-soft-lg mx-auto max-w-2xl rounded-3xl p-8 sm:p-12">
			<!-- ── Inputs ── -->
			<div class="grid grid-cols-1 gap-8 sm:grid-cols-2">
				<!-- Missed calls per week -->
				<div>
					<div class="mb-4 text-center">
						<span
							class="text-foreground inline-block min-w-[3ch] text-3xl font-extrabold tracking-tight tabular-nums sm:text-4xl"
						>
							{missedPerWeek}
						</span>
						<p class="text-muted-foreground mt-1 text-sm font-medium">{m.website_losscalc_missed_label()}</p>
					</div>
					<Slider
						min={cfg.missedPerWeek.min}
						max={cfg.missedPerWeek.max}
						step={cfg.missedPerWeek.step}
						ariaLabel={m.website_losscalc_missed_label()}
						bind:value={missedPerWeek}
					/>
					<div class="text-muted-foreground mt-2 flex justify-between text-xs tabular-nums">
						<span>{cfg.missedPerWeek.min}</span>
						<span>{cfg.missedPerWeek.max}</span>
					</div>
				</div>

				<!-- Average check -->
				<div>
					<div class="mb-4 text-center">
						<span
							class="text-foreground inline-block min-w-[7ch] text-3xl font-extrabold tracking-tight tabular-nums sm:text-4xl"
						>
							{fmt(avgCheck)}
						</span>
						<span class="text-muted-foreground ml-1 text-lg font-medium">₽</span>
						<p class="text-muted-foreground mt-1 text-sm font-medium">{m.website_losscalc_check_label()}</p>
					</div>
					<Slider
						min={cfg.avgCheck.min}
						max={cfg.avgCheck.max}
						step={cfg.avgCheck.step}
						ariaLabel={m.website_losscalc_check_label()}
						formatValue={checkValueText}
						bind:value={avgCheck}
					/>
					<div class="text-muted-foreground mt-2 flex justify-between text-xs tabular-nums">
						<span>{fmt(cfg.avgCheck.min)}</span>
						<span>{fmt(cfg.avgCheck.max)}</span>
					</div>
				</div>
			</div>

			<div aria-live="polite" aria-atomic="true">
				<!-- ── Loss result ── -->
				<div class="mt-10 text-center">
					<p class="text-muted-foreground text-sm font-medium">{m.website_losscalc_loss_label()}</p>
					<p class="text-foreground mt-2 text-3xl font-extrabold tracking-tight tabular-nums sm:text-4xl">
						{fmt(lossLow.value)} – {fmt(lossHigh.value)}
					</p>
					<p class="text-muted-foreground mt-1 text-sm">{m.website_losscalc_per_month()}</p>
				</div>

				<!-- ── Anchor: alloya price + featured payback ── -->
				<div class="border-border mt-8 border-t pt-6 text-center">
					<p class="text-foreground text-base font-semibold sm:text-lg">
						{m.website_losscalc_anchor_prefix()}
						<span class="text-primary tabular-nums">{fmt(LOSS.ANCHOR_PRICE)} ₽ / мес</span>
					</p>
					<p class="text-muted-foreground mt-5 text-sm">{m.website_losscalc_payback_lead()}</p>
					<p class="text-primary text-3xl font-extrabold tracking-tight tabular-nums sm:text-4xl">
						{paybackAnim.value}
					</p>
					<p class="text-foreground text-sm font-medium">{m.website_losscalc_payback_unit({ clients: payback })}</p>
					<Button href={localizeHref('/pricing')} variant="default" size="lg" class="mt-6 rounded-xl px-8">
						{m.website_losscalc_cta()}
					</Button>
				</div>
			</div>
		</div>

		<p class="text-muted-foreground mx-auto mt-8 max-w-xl text-center text-sm">
			{m.website_losscalc_footer({ sharePct })}
		</p>
	</div>
</Section>
