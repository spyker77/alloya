<script lang="ts">
	import * as m from '$lib/i18n/messages-shared';
	import { trial } from '$lib/stores/trial.svelte';
	import { NoticeBanner } from '$lib/components/ui/notice-banner';
	import { Button } from '$lib/components/ui/button';
	import { TriangleAlert, CircleAlert } from 'lucide-svelte';
	import { storage } from '$lib/utils/storage';

	const NUDGE_THRESHOLD = 0.8;

	type Severity = 'ending' | 'at-cap';

	const severity = $derived.by<Severity | null>(() => {
		const s = trial.state.summary;
		if (!s) return null;
		if (s.at_cap) return 'at-cap';
		if (s.included_minutes <= 0) return null;
		const usedFraction = (s.included_minutes - s.remaining_minutes) / s.included_minutes;
		return usedFraction >= NUDGE_THRESHOLD ? 'ending' : null;
	});

	// "ending" dismissal is per-day; "at-cap" is non-dismissible.
	const dismissKey = $derived.by(() => {
		if (severity !== 'ending') return null;
		const day = new Date().toISOString().slice(0, 10);
		return `trial-banner-ending-dismissed-${day}`;
	});

	let isDismissed = $state(false);
	$effect(() => {
		if (!dismissKey) {
			isDismissed = false;
			return;
		}
		isDismissed = storage.get(dismissKey) === '1';
	});

	function dismiss() {
		if (!dismissKey) return;
		storage.set(dismissKey, '1');
		isDismissed = true;
	}
</script>

{#if severity && !isDismissed}
	{@const variant = severity === 'at-cap' ? 'error' : 'warning'}
	{@const icon = severity === 'at-cap' ? CircleAlert : TriangleAlert}
	{@const remaining = trial.state.summary?.remaining_minutes ?? 0}
	{@const included = trial.state.summary?.included_minutes ?? 0}

	<div data-testid="trial-banner" data-severity={severity}>
		<NoticeBanner
			{variant}
			{icon}
			title={severity === 'at-cap' ? m.trial_banner_atcap_heading() : m.trial_banner_ending_heading()}
			onDismiss={severity === 'at-cap' ? undefined : dismiss}
			dismissLabel={m.trial_banner_dismiss()}
		>
			{#if severity === 'at-cap'}
				{m.trial_banner_atcap_body()}
			{:else}
				{m.trial_banner_ending_body({ remaining, included })}
			{/if}
			{#snippet actions()}
				<Button
					variant={severity === 'at-cap' ? 'default' : 'outline'}
					size="sm"
					href="/dashboard/settings?tab=billing"
					data-testid="trial-banner-cta"
				>
					{m.trial_banner_cta_subscribe()}
				</Button>
			{/snippet}
		</NoticeBanner>
	</div>
{/if}
