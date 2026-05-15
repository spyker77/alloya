<script lang="ts">
	import * as m from '$lib/i18n/messages-dashboard';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';

	type SentimentData = {
		positive: number;
		neutral: number;
		negative: number;
		total: number;
	};

	let { sentiment, triggerAnimation = true }: { sentiment: SentimentData; triggerAnimation?: boolean } = $props();

	let sentimentReady = $state(false);

	$effect(() => {
		if (sentiment.total > 0) {
			if (triggerAnimation) {
				sentimentReady = false;
				// Double RAF ensures the browser has painted the reset (scaleX(0))
				// before transitioning to the target scale.
				requestAnimationFrame(() => {
					requestAnimationFrame(() => {
						sentimentReady = true;
					});
				});
			} else {
				sentimentReady = true;
			}
		}
	});
</script>

<Card>
	<CardHeader>
		<CardTitle>{m.dashboard_sentimentbreakdown()}</CardTitle>
		<CardDescription>{m.dashboard_sentimentdesc()}</CardDescription>
	</CardHeader>
	<CardContent>
		{#if sentiment.total === 0}
			<div class="text-muted-foreground py-8 text-center text-sm">
				{m.dashboard_nosentimentdata()}
			</div>
		{:else}
			<div class="space-y-4">
				<!-- Positive -->
				<div class="space-y-2">
					<div class="flex items-center justify-between text-sm">
						<div class="flex items-center gap-2">
							<div class="bg-success h-3 w-3 rounded-full"></div>
							<span>{m.dashboard_sentimentpositive()}</span>
						</div>
						<span class="font-medium">{sentiment.positive}</span>
					</div>
					<div class="bg-muted h-2 w-full overflow-hidden rounded-full">
						<div
							class="bg-success progress-animated h-full w-full rounded-full"
							style:transform="scaleX({sentimentReady && sentiment.total > 0
								? sentiment.positive / sentiment.total
								: 0})"
						></div>
					</div>
				</div>

				<!-- Neutral -->
				<div class="space-y-2">
					<div class="flex items-center justify-between text-sm">
						<div class="flex items-center gap-2">
							<div class="bg-muted-foreground h-3 w-3 rounded-full"></div>
							<span>{m.dashboard_sentimentneutral()}</span>
						</div>
						<span class="font-medium">{sentiment.neutral}</span>
					</div>
					<div class="bg-muted h-2 w-full overflow-hidden rounded-full">
						<div
							class="bg-muted-foreground progress-animated h-full w-full rounded-full"
							style:transform="scaleX({sentimentReady && sentiment.total > 0
								? sentiment.neutral / sentiment.total
								: 0})"
						></div>
					</div>
				</div>

				<!-- Negative -->
				<div class="space-y-2">
					<div class="flex items-center justify-between text-sm">
						<div class="flex items-center gap-2">
							<div class="bg-error h-3 w-3 rounded-full"></div>
							<span>{m.dashboard_sentimentnegative()}</span>
						</div>
						<span class="font-medium">{sentiment.negative}</span>
					</div>
					<div class="bg-muted h-2 w-full overflow-hidden rounded-full">
						<div
							class="bg-error progress-animated h-full w-full rounded-full"
							style:transform="scaleX({sentimentReady && sentiment.total > 0
								? sentiment.negative / sentiment.total
								: 0})"
						></div>
					</div>
				</div>

				<!-- Summary -->
				<div class="text-muted-foreground border-t pt-3 text-xs">
					{m.dashboard_sentimentanalyzed({ count: sentiment.total })}
				</div>
			</div>
		{/if}
	</CardContent>
</Card>
