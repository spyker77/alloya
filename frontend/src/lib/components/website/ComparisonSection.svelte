<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import { CircleCheck, CircleX } from 'lucide-svelte';
	import SectionHeading from './SectionHeading.svelte';

	type Column = {
		header: () => string;
		points: Array<() => string>;
		tone: 'legacy' | 'alloya';
	};

	const columns: Column[] = [
		{
			tone: 'legacy',
			header: m.website_vslegacy_legacy_header,
			points: [
				m.website_vslegacy_legacy_point1,
				m.website_vslegacy_legacy_point2,
				m.website_vslegacy_legacy_point3,
				m.website_vslegacy_legacy_point4,
				m.website_vslegacy_legacy_point5
			]
		},
		{
			tone: 'alloya',
			header: m.website_vslegacy_alloya_header,
			points: [
				m.website_vslegacy_alloya_point1,
				m.website_vslegacy_alloya_point2,
				m.website_vslegacy_alloya_point3,
				m.website_vslegacy_alloya_point4,
				m.website_vslegacy_alloya_point5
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
				<div class="glass shadow-soft-lg rounded-2xl p-6 sm:p-8">
					<h3 class="text-foreground text-lg font-bold">{col.header()}</h3>

					<ul class="border-border mt-5 space-y-3 border-t pt-5 text-sm">
						{#each col.points as point, i (i)}
							<li class="flex items-start gap-2">
								{#if col.tone === 'alloya'}
									<CircleCheck class="text-success-700 mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
								{:else}
									<CircleX class="text-error-700 mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
								{/if}
								<span class="text-muted-foreground">{point()}</span>
							</li>
						{/each}
					</ul>
				</div>
			{/each}
		</div>
	</div>
</section>
