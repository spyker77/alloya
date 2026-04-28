<script lang="ts">
	/**
	 * Trial banner with two states: ``ending`` (≥80% minutes consumed,
	 * warning tone, dismissible per-day) and ``at-cap`` (100%, error tone,
	 * non-dismissible — calls are blocked).
	 */
	import * as m from '$lib/i18n/messages';
	import { trial } from '$lib/stores/trial.svelte';
	import { Alert } from '$lib/components/ui/alert';
	import { Button } from '$lib/components/ui/button';
	import { AlertTriangle, CircleAlert, X } from 'lucide-svelte';
	import { storage } from '$lib/storage';

	/** Fire the "ending" nudge once usage crosses this fraction of the cap. */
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
	{@const icon = severity === 'at-cap' ? CircleAlert : AlertTriangle}
	{@const remaining = trial.state.summary?.remaining_minutes ?? 0}
	{@const included = trial.state.summary?.included_minutes ?? 0}

	<div data-testid="trial-banner" data-severity={severity}>
		<Alert {variant} {icon} class="mb-4 flex items-start gap-3">
			<div class="flex flex-1 items-start justify-between gap-4">
				<div class="flex-1 space-y-1">
					<p class="font-medium">
						{#if severity === 'at-cap'}
							{m.trial_banner_atcap_heading()}
						{:else}
							{m.trial_banner_ending_heading()}
						{/if}
					</p>
					<p class="text-sm opacity-90">
						{#if severity === 'at-cap'}
							{m.trial_banner_atcap_body()}
						{:else}
							{m.trial_banner_ending_body({ remaining, included })}
						{/if}
					</p>
				</div>
				<div class="flex shrink-0 items-center gap-2">
					<Button
						variant={severity === 'at-cap' ? 'default' : 'outline'}
						size="sm"
						href="/dashboard/settings?tab=billing"
						data-testid="trial-banner-cta"
					>
						{m.trial_banner_cta_subscribe()}
					</Button>
					{#if severity !== 'at-cap'}
						<button
							type="button"
							onclick={dismiss}
							aria-label={m.trial_banner_dismiss()}
							class="text-foreground/50 hover:text-foreground cursor-pointer rounded p-1"
							data-testid="trial-banner-dismiss"
						>
							<X class="h-4 w-4" />
						</button>
					{/if}
				</div>
			</div>
		</Alert>
	</div>
{/if}
