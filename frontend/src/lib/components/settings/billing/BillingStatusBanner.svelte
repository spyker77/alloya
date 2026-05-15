<script lang="ts">
	import * as m from '$lib/i18n/messages-dashboard';
	import type { BillingOverviewResponse } from '$lib/api/generated';
	import { Alert } from '$lib/components/ui/alert';
	import { Button } from '$lib/components/ui/button';
	import { TriangleAlert, CircleAlert } from 'lucide-svelte';
	import { SubscriptionStatus } from '$lib/constants';

	interface Props {
		overview: BillingOverviewResponse | null;
		onTopupClick: () => void;
	}

	let { overview, onTopupClick }: Props = $props();

	// 100 ₽ (matches the topup minimum) — fallback when auto-reload isn't set.
	const DEFAULT_LOW_THRESHOLD_KOPECKS = 10_000;

	type Kind = 'spend_cap' | 'bundle_exhausted' | 'balance_low';

	const banner = $derived.by<Kind | null>(() => {
		if (!overview) return null;
		const sub = overview.subscription;
		if (!sub) return null;

		const periodBilled = overview.period_billed_minor ?? 0;
		const periodSeconds = overview.period_seconds_used ?? 0;

		if (sub.spend_cap !== null && sub.spend_cap !== undefined && sub.spend_cap > 0) {
			if (periodBilled >= sub.spend_cap) return 'spend_cap';
		}

		const isPaidActive = sub.status === SubscriptionStatus.ACTIVE || sub.status === SubscriptionStatus.PAST_DUE;
		if (!isPaidActive) return null;

		const includedSeconds = (sub.plan?.included_minutes ?? 0) * 60;
		const bundleExhausted = includedSeconds > 0 && periodSeconds >= includedSeconds;

		if (bundleExhausted && sub.credit_balance <= 0) return 'bundle_exhausted';

		// Suppressed until the bundle is drained — otherwise it misleads users
		// who still have plenty of included minutes left.
		const threshold = sub.auto_reload_threshold_minor ?? DEFAULT_LOW_THRESHOLD_KOPECKS;
		if (bundleExhausted && sub.credit_balance > 0 && sub.credit_balance < threshold) {
			return 'balance_low';
		}

		return null;
	});
</script>

{#if banner}
	{@const variant = banner === 'balance_low' ? 'warning' : 'error'}
	{@const icon = banner === 'balance_low' ? TriangleAlert : CircleAlert}
	<div data-testid="billing-status-banner" data-kind={banner}>
		<Alert {variant} {icon} class="mb-4 flex items-start gap-3">
			<div class="flex flex-1 items-start justify-between gap-4">
				<div class="flex-1 space-y-1">
					<p class="font-medium">
						{#if banner === 'spend_cap'}
							{m.billing_banner_spend_cap_heading()}
						{:else if banner === 'bundle_exhausted'}
							{m.billing_banner_bundle_exhausted_heading()}
						{:else}
							{m.billing_banner_balance_low_heading()}
						{/if}
					</p>
					<p class="text-sm opacity-90">
						{#if banner === 'spend_cap'}
							{m.billing_banner_spend_cap_body()}
						{:else if banner === 'bundle_exhausted'}
							{m.billing_banner_bundle_exhausted_body()}
						{:else}
							{m.billing_banner_balance_low_body()}
						{/if}
					</p>
				</div>
				<div class="flex shrink-0 items-center gap-2">
					{#if banner === 'spend_cap'}
						<Button variant="outline" size="sm" href="#billing-spend-cap" data-testid="billing-status-banner-cta">
							{m.billing_banner_cta_adjust_cap()}
						</Button>
					{:else}
						<Button
							variant={banner === 'bundle_exhausted' ? 'default' : 'outline'}
							size="sm"
							onclick={onTopupClick}
							data-testid="billing-status-banner-cta"
						>
							{m.billing_banner_cta_topup()}
						</Button>
					{/if}
				</div>
			</div>
		</Alert>
	</div>
{/if}
