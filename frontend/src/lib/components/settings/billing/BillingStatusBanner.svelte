<script lang="ts">
	import * as m from '$lib/i18n/messages-dashboard';
	import type { BillingOverviewResponse } from '$lib/api/generated';
	import { NoticeBanner } from '$lib/components/ui/notice-banner';
	import { Button } from '$lib/components/ui/button';
	import { TriangleAlert, CircleAlert } from 'lucide-svelte';
	import type { Runway } from '$lib/utils';
	import { SubscriptionStatus } from '$lib/constants';
	import { translateKey } from '$lib/i18n/lookups-dashboard';
	import { hasLapsed } from './helpers';

	interface Props {
		overview: BillingOverviewResponse | null;
		runway: Runway | null;
		onTopupClick: () => void;
		onResubscribeClick: () => void;
	}

	let { overview, runway, onTopupClick, onResubscribeClick }: Props = $props();

	type Kind =
		'past_due' | 'cancelled' | 'spend_cap' | 'bundle_exhausted' | 'payment_pending' | 'blocked' | 'balance_low';

	const hasBalance = $derived((overview?.subscription?.credit_balance ?? 0) > 0);

	const banner = $derived.by<Kind | null>(() => {
		const sub = overview?.subscription;
		if (!sub) return null;

		if (overview?.calls_admitted === false) {
			switch (overview.calls_blocked_i18n_key) {
				case 'billing_blocked_spend_cap':
					return 'spend_cap';
				case 'billing_blocked_cancelled':
					return 'cancelled';
				case 'billing_blocked_bundle_exhausted':
					return 'bundle_exhausted';
				case 'billing_blocked_unpaid':
					return 'past_due';
				case 'billing_blocked_payment_pending':
					return 'payment_pending';
				case 'billing_blocked_trial_exhausted':
					return null; // TrialBanner is non-dismissible there and carries the same action
				default:
					return 'blocked';
			}
		}

		// Admitted, but still worth saying: the renewal has not been paid and the balance is covering it.
		if (sub.status === SubscriptionStatus.PAST_DUE) return 'past_due';
		if (runway?.kind !== 'plan') return null;
		if (runway.balanceLow) return 'balance_low';
		return null;
	});

	// One row per kind beats a five-way if/else repeated for heading, body, variant and action.
	const view = $derived.by(() => {
		if (!banner) return null;
		switch (banner) {
			case 'past_due':
				return {
					variant: hasBalance ? 'warning' : 'error',
					icon: hasBalance ? TriangleAlert : CircleAlert,
					heading: m.billing_banner_past_due_heading(),
					body: hasBalance ? m.billing_banner_past_due_body_balance() : m.billing_banner_past_due_body(),
					action: hasLapsed(overview?.subscription?.status) ? 'resubscribe' : 'topup'
				} as const;
			case 'cancelled':
				return {
					variant: 'error',
					icon: CircleAlert,
					heading: m.billing_banner_cancelled_heading(),
					body: m.billing_banner_cancelled_body(),
					action: 'resubscribe'
				} as const;
			case 'spend_cap':
				return {
					variant: 'error',
					icon: CircleAlert,
					heading: m.billing_banner_spend_cap_heading(),
					body: m.billing_banner_spend_cap_body(),
					action: 'adjust_cap'
				} as const;
			case 'bundle_exhausted':
				return {
					variant: 'error',
					icon: CircleAlert,
					heading: m.billing_banner_bundle_exhausted_heading(),
					body: m.billing_banner_bundle_exhausted_body(),
					action: 'topup'
				} as const;
			case 'balance_low':
				return {
					variant: 'warning',
					icon: TriangleAlert,
					heading: m.billing_banner_balance_low_heading(),
					body: m.billing_banner_balance_low_body(),
					action: 'topup'
				} as const;
			case 'payment_pending':
				return {
					variant: 'warning',
					icon: TriangleAlert,
					heading: m.billing_banner_payment_pending_heading(),
					body: m.billing_banner_payment_pending_body(),
					action: 'none'
				} as const;
			case 'blocked':
				return {
					variant: 'error',
					icon: CircleAlert,
					heading: translateKey(overview?.calls_blocked_i18n_key ?? ''),
					body: m.billing_banner_blocked_body(),
					action: 'none'
				} as const;
		}
	});
</script>

{#if banner && view}
	<div data-testid="billing-status-banner" data-kind={banner}>
		<NoticeBanner variant={view.variant} icon={view.icon} title={view.heading}>
			{view.body}
			{#snippet actions()}
				{#if view.action === 'adjust_cap'}
					<Button variant="outline" size="sm" href="#billing-spend-cap" data-testid="billing-status-banner-cta">
						{m.billing_banner_cta_adjust_cap()}
					</Button>
				{:else if view.action === 'resubscribe'}
					<Button variant="default" size="sm" onclick={onResubscribeClick} data-testid="billing-status-banner-cta">
						{m.billing_banner_cta_resubscribe()}
					</Button>
				{:else if view.action !== 'none'}
					<Button
						variant={view.variant === 'error' ? 'default' : 'outline'}
						size="sm"
						onclick={onTopupClick}
						data-testid="billing-status-banner-cta"
					>
						{m.billing_banner_cta_topup()}
					</Button>
				{/if}
			{/snippet}
		</NoticeBanner>
	</div>
{/if}
