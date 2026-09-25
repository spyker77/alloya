<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import {
		AudioLines,
		Brain,
		Bug,
		CircleAlert,
		Ear,
		FileSearch,
		FlaskConical,
		Hand,
		Hourglass,
		PhoneCall,
		RefreshCw,
		Repeat2,
		Route,
		Scale,
		ShieldCheck,
		Volume2
	} from '@lucide/svelte';

	import { formatDate, formatLatency, formatNumber } from '$lib/utils';
	import { TURN_TAKING_BENCHMARK, benchmarkCondition, type BenchmarkOutcome } from '$lib/data/turn-taking-benchmark';
	import PageMeta from '$lib/components/website/PageMeta.svelte';
	import PageHero from '$lib/components/website/PageHero.svelte';
	import Section from '$lib/components/website/Section.svelte';
	import SectionHeading from '$lib/components/website/SectionHeading.svelte';
	import TagBadge from '$lib/components/website/TagBadge.svelte';
	import IndustryStatBar from '$lib/components/website/IndustryStatBar.svelte';
	import FeatureCard from '$lib/components/website/FeatureCard.svelte';
	import CtaSection from '$lib/components/website/CtaSection.svelte';

	const benchmark = TURN_TAKING_BENCHMARK;
	const clean = benchmarkCondition('clean');
	const cafe = benchmarkCondition('cafe');
	const measuredOn = formatDate(benchmark.measuredOn, 'date');
	const calls = m.website_technology_calls({ count: benchmark.calls });

	function outOf(outcome: BenchmarkOutcome): string {
		return m.website_technology_outof(outcome);
	}

	const stats = [
		{ value: formatLatency(benchmark.soonerMs), label: m.website_technology_stat_speed_label() },
		{ value: formatLatency(clean.soonerMs), label: m.website_technology_stat_quiet_speed_label() },
		{
			value: formatNumber(benchmark.cafeBystanderRepliesPerCall.alloya, 1),
			label: m.website_technology_stat_bystander_label({
				baseline: formatNumber(benchmark.cafeBystanderRepliesPerCall.baseline, 1)
			})
		}
	];

	const yandexCapabilities = [
		{ icon: Ear, text: m.website_technology_yandex_f1 },
		{ icon: Brain, text: m.website_technology_yandex_f2 },
		{ icon: AudioLines, text: m.website_technology_yandex_f3 },
		{ icon: FileSearch, text: m.website_technology_yandex_f4 }
	];

	const alloyaCapabilities = [
		{ icon: Hourglass, text: m.website_technology_alloya_f1 },
		{ icon: Hand, text: m.website_technology_alloya_f2 },
		{ icon: Repeat2, text: m.website_technology_alloya_f3 },
		{ icon: Volume2, text: m.website_technology_alloya_f4 },
		{ icon: RefreshCw, text: m.website_technology_alloya_f5 },
		{ icon: Route, text: m.website_technology_alloya_f6 },
		{ icon: ShieldCheck, text: m.website_technology_alloya_f7 }
	];

	const limits = [
		m.website_technology_limits_cafe_answers({ alloya: outOf(cafe.alloya), baseline: outOf(cafe.baseline) }),
		m.website_technology_limits_silent_caller({
			alloya: outOf(benchmark.silentCallerAnsweredBystander.alloya),
			baseline: outOf(benchmark.silentCallerAnsweredBystander.baseline)
		}),
		m.website_technology_limits_tail(),
		m.website_technology_limits_sample({ calls: benchmark.callsPerCondition })
	];

	const testing = [
		{
			icon: FlaskConical,
			title: m.website_technology_testing_simulated_title,
			description: m.website_technology_testing_simulated_description
		},
		{
			icon: PhoneCall,
			title: m.website_technology_testing_live_title,
			description: m.website_technology_testing_live_description
		},
		{
			icon: Scale,
			title: m.website_technology_testing_paired_title,
			description: m.website_technology_testing_paired_description
		},
		{
			icon: Bug,
			title: m.website_technology_testing_redfirst_title,
			description: m.website_technology_testing_redfirst_description
		}
	];
</script>

<PageMeta title={m.website_technology_meta_title()} description={m.website_technology_meta_description()} />

<PageHero title={m.website_technology_hero_title()} subtitle={m.website_technology_hero_subtitle()} />

<Section pad="bottom" ariaLabel={m.website_technology_split_title()}>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_technology_split_title()}{/snippet}
			{#snippet subtitle()}{m.website_technology_split_subtitle()}{/snippet}
		</SectionHeading>

		<div class="mx-auto grid max-w-5xl grid-cols-1 gap-6 md:grid-cols-5">
			<div class="surface border-surface-border shadow-soft rounded-2xl border p-6 sm:p-8 md:col-span-2">
				<TagBadge label={m.website_technology_yandex_label()} size="sm" />
				<h3 class="text-foreground mt-4 text-xl font-bold">{m.website_technology_yandex_title()}</h3>
				<ul class="border-border mt-5 space-y-3 border-t pt-5 text-sm">
					{#each yandexCapabilities as capability (capability.text)}
						<li class="flex items-start gap-3">
							<capability.icon class="text-muted-foreground mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
							<span class="text-muted-foreground">{capability.text()}</span>
						</li>
					{/each}
				</ul>
			</div>

			<div class="surface border-surface-border shadow-soft-lg rounded-2xl border p-6 sm:p-8 md:col-span-3">
				<TagBadge label={m.website_technology_alloya_label()} size="sm" />
				<h3 class="text-foreground mt-4 text-xl font-bold">{m.website_technology_alloya_title()}</h3>
				<ul class="border-border mt-5 grid gap-3 border-t pt-5 text-sm sm:grid-cols-2">
					{#each alloyaCapabilities as capability (capability.text)}
						<li class="flex items-start gap-3">
							<capability.icon class="text-primary mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
							<span class="text-foreground">{capability.text()}</span>
						</li>
					{/each}
				</ul>
			</div>
		</div>
	</div>
</Section>

<Section ariaLabel={m.website_technology_benchmark_title()}>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_technology_benchmark_title()}{/snippet}
			{#snippet subtitle()}{m.website_technology_benchmark_subtitle()}{/snippet}
		</SectionHeading>

		<IndustryStatBar
			class="mx-auto max-w-5xl"
			{stats}
			source={m.website_technology_stat_source({ date: measuredOn, calls })}
		/>

		<div class="surface-frosted border-surface-border shadow-soft mx-auto mt-8 max-w-5xl rounded-2xl border p-6 sm:p-8">
			<h3 class="text-foreground text-lg font-bold">{m.website_technology_table_title()}</h3>
			<p class="text-muted-foreground mt-1 text-sm">
				{m.website_technology_table_caption({ total: benchmark.callsPerCondition })}
			</p>

			<div class="mt-5 flex flex-col gap-4 md:hidden">
				{#each benchmark.conditions as condition (condition.key)}
					<div class="border-border/50 not-first:border-t not-first:pt-4">
						<p class="text-foreground text-sm font-semibold">{condition.label()}</p>
						<dl class="mt-2 grid grid-cols-[1fr_auto] gap-x-4 gap-y-1 text-sm tabular-nums">
							<dt class="text-muted-foreground">{m.website_technology_table_col_alloya()}</dt>
							<dd class="text-foreground text-right font-medium">{outOf(condition.alloya)}</dd>
							<dt class="text-muted-foreground">{m.website_technology_table_col_baseline()}</dt>
							<dd class="text-foreground text-right">{outOf(condition.baseline)}</dd>
							<dt class="text-muted-foreground">{m.website_technology_table_col_sooner()}</dt>
							<dd class="text-primary text-right font-medium">{formatLatency(condition.soonerMs)}</dd>
						</dl>
					</div>
				{/each}
			</div>

			<div class="hidden md:block">
				<table class="mt-5 w-full text-sm tabular-nums">
					<thead>
						<tr class="text-muted-foreground text-left">
							<th class="pr-4 pb-3 font-medium">{m.website_technology_table_col_condition()}</th>
							<th class="pr-4 pb-3 text-right font-medium">{m.website_technology_table_col_alloya()}</th>
							<th class="pr-4 pb-3 text-right font-medium">{m.website_technology_table_col_baseline()}</th>
							<th class="pb-3 text-right font-medium">{m.website_technology_table_col_sooner()}</th>
						</tr>
					</thead>
					<tbody class="text-foreground">
						{#each benchmark.conditions as condition (condition.key)}
							<tr class="border-border/50 border-t">
								<td class="py-3 pr-4">{condition.label()}</td>
								<td class="py-3 pr-4 text-right font-medium">{outOf(condition.alloya)}</td>
								<td class="text-muted-foreground py-3 pr-4 text-right">{outOf(condition.baseline)}</td>
								<td class="text-primary py-3 text-right font-medium">{formatLatency(condition.soonerMs)}</td>
							</tr>
						{/each}
					</tbody>
				</table>
			</div>
		</div>

		<div class="mx-auto mt-8 grid max-w-5xl grid-cols-1 gap-6 md:grid-cols-2">
			<div class="surface border-surface-border shadow-soft rounded-2xl border p-6 sm:p-8">
				<h3 class="text-foreground text-lg font-bold">{m.website_technology_limits_title()}</h3>
				<ul class="border-border mt-5 space-y-3 border-t pt-5 text-sm">
					{#each limits as limit (limit)}
						<li class="flex items-start gap-2">
							<CircleAlert class="text-warning-700 mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
							<span class="text-muted-foreground">{limit}</span>
						</li>
					{/each}
				</ul>
			</div>

			<div class="surface border-surface-border shadow-soft rounded-2xl border p-6 sm:p-8">
				<h3 class="text-foreground text-lg font-bold">{m.website_technology_method_title()}</h3>
				<p class="text-muted-foreground border-border mt-5 border-t pt-5 text-sm leading-relaxed">
					{m.website_technology_method_body({ date: measuredOn, calls, pairs: benchmark.pairs })}
				</p>
			</div>
		</div>
	</div>
</Section>

<Section ariaLabel={m.website_technology_testing_title()}>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_technology_testing_title()}{/snippet}
			{#snippet subtitle()}{m.website_technology_testing_subtitle()}{/snippet}
		</SectionHeading>

		<div class="mx-auto grid max-w-5xl grid-cols-1 gap-6 md:grid-cols-2">
			{#each testing as practice (practice.title)}
				<FeatureCard icon={practice.icon} title={practice.title()} description={practice.description()} />
			{/each}
		</div>
	</div>
</Section>

<CtaSection
	title={m.website_technology_cta_title()}
	subtitle={m.website_technology_cta_subtitle()}
	compact
	primaryHref="/"
	primaryLabel={m.website_testcall_submit()}
/>
