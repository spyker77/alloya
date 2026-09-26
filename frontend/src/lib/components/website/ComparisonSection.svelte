<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import { ArrowRight, CircleAlert, CircleCheck, CircleX } from '@lucide/svelte';
	import SectionHeading from './SectionHeading.svelte';

	type Verdict = 'win' | 'loss' | 'caveat';

	type Point = {
		text: () => string;
		verdict: Verdict;
	};

	type Column = {
		header: () => string;
		points: Point[];
		tone: 'legacy' | 'alloya';
	};

	const VERDICT_ICON = { win: CircleCheck, loss: CircleX, caveat: CircleAlert };
	const VERDICT_CLASS = {
		win: 'text-success-700',
		loss: 'text-error-700',
		caveat: 'text-warning-700'
	};

	const columns: Column[] = [
		{
			tone: 'legacy',
			header: m.website_vslegacy_legacy_header,
			points: [
				{ text: m.website_vslegacy_legacy_point1, verdict: 'loss' },
				{ text: m.website_vslegacy_legacy_point2, verdict: 'loss' },
				{ text: m.website_vslegacy_legacy_point3, verdict: 'loss' },
				{ text: m.website_vslegacy_legacy_point4, verdict: 'loss' },
				{ text: m.website_vslegacy_legacy_point5, verdict: 'loss' },
				{ text: m.website_vslegacy_legacy_point6, verdict: 'win' }
			]
		},
		{
			tone: 'alloya',
			header: m.website_vslegacy_alloya_header,
			points: [
				{ text: m.website_vslegacy_alloya_point1, verdict: 'win' },
				{ text: m.website_vslegacy_alloya_point2, verdict: 'win' },
				{ text: m.website_vslegacy_alloya_point3, verdict: 'win' },
				{ text: m.website_vslegacy_alloya_point4, verdict: 'win' },
				{ text: m.website_vslegacy_alloya_point5, verdict: 'win' },
				{ text: m.website_vslegacy_alloya_point6, verdict: 'caveat' }
			]
		}
	];
</script>

<section
	aria-label={m.website_vslegacy_title()}
	class="py-20 [contain-intrinsic-size:auto_600px] [content-visibility:auto] sm:py-28 lg:py-32"
>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_vslegacy_title()}{/snippet}
			{#snippet subtitle()}{m.website_vslegacy_subtitle()}{/snippet}
		</SectionHeading>

		<div class="mx-auto grid max-w-5xl grid-cols-1 gap-6 md:grid-cols-2">
			{#each columns as col (col.tone)}
				<div class="surface border-surface-border shadow-soft-lg rounded-2xl border p-6 sm:p-8">
					<h3 class="text-foreground text-lg font-bold">{col.header()}</h3>

					<ul class="border-border mt-5 space-y-3 border-t pt-5 text-sm">
						{#each col.points as point, i (i)}
							{@const Icon = VERDICT_ICON[point.verdict]}
							<li class="flex items-start gap-2">
								<Icon class="mt-0.5 h-4 w-4 shrink-0 {VERDICT_CLASS[point.verdict]}" aria-hidden="true" />
								<span class="text-muted-foreground">{point.text()}</span>
							</li>
						{/each}
					</ul>
				</div>
			{/each}
		</div>

		<p class="mt-8 text-center text-sm">
			<a
				href="/technology"
				class="text-primary hover:text-primary/80 inline-flex items-center gap-1 font-medium transition-colors"
			>
				{m.website_vslegacy_technology_link()}
				<ArrowRight class="h-3.5 w-3.5" aria-hidden="true" />
			</a>
		</p>
	</div>
</section>
