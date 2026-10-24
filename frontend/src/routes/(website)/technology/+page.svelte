<script lang="ts">
	import * as m from '#lib/i18n/messages-website.js';
	import {
		AudioLines,
		Brain,
		Bug,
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
		Timer,
		Volume2
	} from '@lucide/svelte';

	import {
		applySortDirection,
		compareNullableNumbers,
		formatDate,
		formatLatency,
		toggleSort,
		type SortDirection
	} from '#lib/utils/index.js';
	import {
		TURN_TAKING_BENCHMARK,
		type BenchmarkCondition,
		type BenchmarkOutcome
	} from '#lib/data/turn-taking-benchmark.js';
	import { DisclosureButton } from '#lib/components/ui/disclosure-button/index.js';
	import { SortableTableHead } from '#lib/components/ui/table/index.js';
	import PageMeta from '#lib/components/website/PageMeta.svelte';
	import PageHero from '#lib/components/website/PageHero.svelte';
	import Section from '#lib/components/website/Section.svelte';
	import SectionHeading from '#lib/components/website/SectionHeading.svelte';
	import TagBadge from '#lib/components/website/TagBadge.svelte';
	import FeatureCard from '#lib/components/website/FeatureCard.svelte';
	import CtaSection from '#lib/components/website/CtaSection.svelte';

	const benchmark = TURN_TAKING_BENCHMARK;
	let expanded = $state(false);
	let methodExpanded = $state(false);
	type ConditionColumn = 'condition' | 'outcome' | 'onset' | 'timing';
	let sortColumn = $state<ConditionColumn | null>(null);
	let sortDirection = $state<SortDirection>('asc');
	const conditions: BenchmarkCondition[] = $derived.by(() => {
		const column = sortColumn;
		if (column === null) return benchmark.conditions;
		return benchmark.conditions.toSorted((a, b) => {
			switch (column) {
				case 'condition':
					return applySortDirection(a.label().localeCompare(b.label(), 'ru'), sortDirection);
				case 'outcome':
					return applySortDirection(a.outcome.hits / a.outcome.total - b.outcome.hits / b.outcome.total, sortDirection);
				case 'onset':
					return compareNullableNumbers(a.onsetMs, b.onsetMs, sortDirection);
				case 'timing':
					return compareNullableNumbers(
						a.timing.total ? a.timing.hits / a.timing.total : null,
						b.timing.total ? b.timing.hits / b.timing.total : null,
						sortDirection
					);
			}
		});
	});
	function sortBy(column: ConditionColumn): void {
		const next = toggleSort(sortColumn, sortDirection, column);
		sortColumn = next.column;
		sortDirection = next.direction;
	}
	const measuredOn = formatDate(benchmark.measuredOn, 'date');

	function outOf(outcome: BenchmarkOutcome): string {
		return m.website_technology_outof(outcome);
	}

	const metrics = [
		{
			icon: FileSearch,
			label: m.website_technology_stat_grounded_label(),
			value: outOf(benchmark.grounded),
			detail: m.website_technology_stat_grounded_detail()
		},
		{
			icon: Timer,
			label: m.website_technology_stat_timing_label(),
			value: formatLatency(benchmark.onsetMs.p50),
			detail: m.website_technology_stat_timing_detail()
		},
		{
			icon: Ear,
			label: m.website_technology_stat_bystander_label(),
			value: outOf(benchmark.bystanderReplies),
			detail: m.website_technology_stat_bystander_detail()
		}
	];
	const timings = [
		{ label: m.website_technology_timing_onset, values: benchmark.onsetMs },
		{ label: m.website_technology_timing_completion, values: benchmark.completionMs }
	];
	const method = [
		{
			title: m.website_technology_method_sample_title(),
			body: m.website_technology_method_sample({
				perCondition: m.website_technology_calls({ count: benchmark.callsPerCondition })
			})
		},
		{ title: m.website_technology_method_line_title(), body: m.website_technology_method_line() },
		{
			title: m.website_technology_method_scoring_title(),
			body: m.website_technology_method_scoring({ calls: benchmark.calls, unknown: benchmark.unknownAssessments })
		},
		{ title: m.website_technology_method_scope_title(), body: m.website_technology_method_scope() }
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

<Section ariaLabel={m.website_technology_split_title()}>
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
							<span class="text-muted-foreground text-pretty">{capability.text()}</span>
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
							<span class="text-foreground text-pretty">{capability.text()}</span>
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

		<div class="surface-frosted border-surface-border shadow-soft mx-auto max-w-5xl rounded-2xl border p-6 sm:p-8">
			<dl class="grid gap-8 md:grid-cols-3 md:gap-6">
				{#each metrics as metric (metric.label)}
					<div class="grid grid-cols-[2rem_1fr] gap-x-3 md:flex md:flex-col md:items-center md:text-center">
						<div
							class="bg-primary/10 row-span-3 self-start rounded-xl p-2 md:mb-4 md:self-auto md:p-3"
							aria-hidden="true"
						>
							<metric.icon class="text-primary h-4 w-4 md:h-6 md:w-6" />
						</div>
						<dt class="text-foreground text-sm font-semibold">{metric.label}</dt>
						<dd
							class="text-foreground mt-3 text-3xl font-extrabold tracking-tight whitespace-nowrap tabular-nums lg:text-4xl"
						>
							{metric.value}
						</dd>
						<dd class="text-muted-foreground mt-3 max-w-64 text-sm leading-relaxed text-pretty">{metric.detail}</dd>
					</div>
				{/each}
			</dl>
			<div class="border-border/50 mt-6 border-t pt-6">
				<h3 class="text-foreground text-base font-semibold text-pretty">
					{m.website_technology_results_total({ passed: outOf(benchmark.strict) })}
				</h3>
				<p class="text-muted-foreground mt-2 text-sm leading-relaxed text-pretty">
					{m.website_technology_results_note()}
				</p>
			</div>
			<div class="border-border/50 mt-6 border-t pt-4">
				<DisclosureButton
					label={m.website_technology_method_title()}
					expanded={methodExpanded}
					onclick={() => (methodExpanded = !methodExpanded)}
					controls="benchmark-method"
				/>
				<div id="benchmark-method" hidden={!methodExpanded}>
					<p class="text-muted-foreground mt-4 text-sm leading-relaxed">
						{m.website_technology_results_failed({ failed: benchmark.strict.total - benchmark.strict.hits })}
					</p>
					<dl class="mt-5 grid gap-6 md:grid-cols-2">
						{#each timings as timing (timing.label)}
							<div>
								<dt class="text-foreground font-semibold">{timing.label()}</dt>
								<dd class="text-foreground mt-2 tabular-nums">
									{m.website_technology_timing_values({
										median: formatLatency(timing.values.p50),
										p90: formatLatency(timing.values.p90)
									})}
								</dd>
							</div>
						{/each}
					</dl>
					<p class="text-muted-foreground mt-4 text-sm leading-relaxed">
						{m.website_technology_timing_coverage({
							observed: outOf(benchmark.timing),
							missing: benchmark.timing.total - benchmark.timing.hits,
							unassessed: benchmark.unassessedQuestions
						})}
					</p>
					<p class="text-muted-foreground mt-4 text-sm leading-relaxed">
						{m.website_technology_timing_clock()}
					</p>
					<dl class="border-border/50 mt-6 grid gap-6 border-t pt-6 md:grid-cols-2">
						{#each method as item (item.title)}
							<div>
								<dt class="text-foreground font-semibold">{item.title}</dt>
								<dd class="text-muted-foreground mt-2 text-sm leading-relaxed">{item.body}</dd>
							</div>
						{/each}
					</dl>
				</div>
			</div>
			<div class="border-border/50 mt-4 border-t pt-4">
				<DisclosureButton
					label={m.website_technology_table_title()}
					{expanded}
					onclick={() => (expanded = !expanded)}
					controls="benchmark-conditions"
				/>
				<div id="benchmark-conditions" hidden={!expanded}>
					<p class="text-muted-foreground mt-4 text-sm leading-relaxed">
						{m.website_technology_table_caption()}
					</p>

					<div class="mt-5 flex flex-col gap-4 md:hidden">
						{#each conditions as condition (condition.key)}
							<div class="border-border/50 not-first:border-t not-first:pt-4">
								<p class="text-foreground text-sm font-semibold">{condition.label()}</p>
								<dl class="mt-2 grid grid-cols-[1fr_auto] gap-x-4 gap-y-1 text-sm tabular-nums">
									<dt class="text-muted-foreground">{m.website_technology_table_col_outcome()}</dt>
									<dd class="text-foreground text-right font-medium">{outOf(condition.outcome)}</dd>
									<dt class="text-muted-foreground">{m.website_technology_table_col_onset()}</dt>
									<dd class="text-foreground text-right">{formatLatency(condition.onsetMs)}</dd>
									<dt class="text-muted-foreground">{m.website_technology_table_col_timing()}</dt>
									<dd class="text-foreground text-right">
										{condition.timing.total ? outOf(condition.timing) : formatLatency(null)}
									</dd>
								</dl>
							</div>
						{/each}
					</div>

					<div class="hidden md:block">
						<table class="mt-5 w-full text-sm">
							<thead>
								<tr class="text-muted-foreground text-left">
									<SortableTableHead
										column="condition"
										label={m.website_technology_table_col_condition()}
										{sortColumn}
										{sortDirection}
										ontoggle={sortBy}
										class="px-0 pr-4"
									/>
									<SortableTableHead
										column="outcome"
										label={m.website_technology_table_col_outcome()}
										{sortColumn}
										{sortDirection}
										ontoggle={sortBy}
										class="px-0 pr-4 text-right"
									/>
									<SortableTableHead
										column="onset"
										label={m.website_technology_table_col_onset()}
										{sortColumn}
										{sortDirection}
										ontoggle={sortBy}
										class="px-0 pr-4 text-right"
									/>
									<SortableTableHead
										column="timing"
										label={m.website_technology_table_col_timing()}
										{sortColumn}
										{sortDirection}
										ontoggle={sortBy}
										class="px-0 text-right"
									/>
								</tr>
							</thead>
							<tbody class="text-foreground">
								{#each conditions as condition (condition.key)}
									<tr class="border-border/50 border-t">
										<td class="py-3 pr-4">
											{condition.label()}
										</td>
										<td class="py-3 pr-4 text-right font-medium tabular-nums">{outOf(condition.outcome)}</td>
										<td class="text-muted-foreground py-3 pr-4 text-right tabular-nums">
											{formatLatency(condition.onsetMs)}
										</td>
										<td class="text-muted-foreground py-3 text-right tabular-nums">
											{condition.timing.total ? outOf(condition.timing) : formatLatency(null)}
										</td>
									</tr>
								{/each}
							</tbody>
						</table>
					</div>
				</div>
			</div>
		</div>
		<p class="text-muted-foreground mt-4 text-center text-sm leading-relaxed text-balance">
			{m.website_technology_stat_source({ date: measuredOn })}
		</p>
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
