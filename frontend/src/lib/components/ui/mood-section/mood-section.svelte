<script lang="ts">
	import * as m from '#lib/i18n/messages-dashboard.js';
	import { callSentimentLabel } from '#lib/i18n/lookups-dashboard.js';
	import { Sentiment } from '#lib/constants.js';
	import { MoodWave } from '#lib/components/ui/mood-wave/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Activity, Smile, Frown, Meh } from '@lucide/svelte';
	import type { MoodPointResponse as MoodPoint } from '#lib/api/generated/index.js';

	interface Props {
		points: MoodPoint[];
		sentiment?: string | null;
		sentimentScore?: number | null;
		progress?: number;
		timeFractions?: number[];
		endFraction?: number;
		step?: number;
		onseek?: (fraction: number) => void;
		class?: string;
	}

	let {
		points,
		sentiment = null,
		sentimentScore = null,
		progress = -1,
		timeFractions,
		endFraction,
		step,
		onseek,
		class: className
	}: Props = $props();
</script>

<div class={className}>
	<div class="mb-3 flex items-center justify-between gap-2">
		<div class="flex items-center gap-2">
			<Activity class="text-muted-foreground h-4 w-4" aria-hidden="true" />
			<span class="text-muted-foreground text-sm font-medium">{m.calls_details_mood()}</span>
		</div>

		{#if sentiment}
			<div
				class="cursor-help"
				title={sentimentScore !== null
					? `${m.calls_details_sentimentscoretooltip()}: ${sentimentScore > 0 ? '+' : ''}${sentimentScore.toFixed(2)}`
					: ''}
			>
				<Badge
					variant={sentiment === Sentiment.POSITIVE
						? 'success'
						: sentiment === Sentiment.NEGATIVE
							? 'error'
							: 'secondary'}
				>
					{#if sentiment === Sentiment.POSITIVE}
						<Smile class="mr-1 h-3 w-3" />
					{:else if sentiment === Sentiment.NEGATIVE}
						<Frown class="mr-1 h-3 w-3" />
					{:else}
						<Meh class="mr-1 h-3 w-3" />
					{/if}
					{callSentimentLabel(sentiment)}
				</Badge>
			</div>
		{/if}
	</div>
	<MoodWave
		{points}
		{sentiment}
		{progress}
		{timeFractions}
		{endFraction}
		{step}
		{onseek}
		class={onseek ? 'px-4' : ''}
	/>
</div>
