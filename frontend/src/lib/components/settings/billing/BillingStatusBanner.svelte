<script lang="ts">
	import * as m from '#lib/i18n/messages-dashboard.js';
	import type { BillingOverviewResponse } from '#lib/api/generated/index.js';
	import { NoticeBanner } from '#lib/components/ui/notice-banner/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { TriangleAlert, CircleAlert } from '@lucide/svelte';
	import { formatDateShort, type Runway } from '#lib/utils/index.js';
	import { SubscriptionStatus } from '#lib/constants.js';
	import { translateKey } from '#lib/i18n/lookups-dashboard.js';
	import { recoveryActionLabel } from './helpers';

	interface Props {
		overview: BillingOverviewResponse | null;
		runway: Runway | null;
		onTopupClick: () => void;
		onResubscribeClick: () => void;
	}

	let { overview, runway, onTopupClick, onResubscribeClick }: Props = $props();

	type Kind =
		| 'past_due'
		| 'grace'
		| 'cancelled'
		| 'spend_cap'
		| 'bundle_exhausted'
		| 'payment_pending'
		| 'payment_recovery'
		| 'blocked'
		| 'balance_low';

	const banner = $derived.by<Kind | null>(() => {
		if (overview?.blocking_payment) return 'payment_recovery';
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
				case 'billing_blocked_suspended':
				case 'billing_blocked_unpaid':
					return 'past_due';
				case 'billing_blocked_payment_pending':
					return 'payment_pending';
				case 'billing_blocked_trial_exhausted':
					return null;
				default:
					return 'blocked';
			}
		}

		if (sub.status === SubscriptionStatus.PAST_DUE && overview?.calls_admitted === true) return 'grace';
		if (runway?.kind !== 'plan') return null;
		if (runway.balanceLow) return 'balance_low';
		return null;
	});

	const view = $derived.by(() => {
		if (!banner) return null;
		switch (banner) {
			case 'payment_recovery':
				return {
					variant: 'warning',
					icon: TriangleAlert,
					heading: m.settings_payment_recovery_title(),
					body: m.settings_payment_recovery_help(),
					action: 'review_payment'
				} as const;
			case 'grace':
				return {
					variant: 'warning',
					icon: TriangleAlert,
					heading: m.billing_banner_past_due_heading(),
					body: m.billing_banner_grace_body(),
					action: overview?.can_subscribe ? 'resubscribe' : 'none'
				} as const;
			case SubscriptionStatus.PAST_DUE:
				return {
					variant: 'error',
					icon: CircleAlert,
					heading: m.billing_banner_past_due_heading(),
					body: overview?.access_terminates_at
						? m.billing_banner_past_due_terminates({ date: formatDateShort(overview.access_terminates_at, true) })
						: m.billing_banner_past_due_body(),
					action: overview?.can_subscribe ? 'resubscribe' : 'none'
				} as const;
			case SubscriptionStatus.CANCELLED:
				return {
					variant: 'error',
					icon: CircleAlert,
					heading: m.billing_banner_cancelled_heading(),
					body: m.billing_banner_cancelled_body(),
					action: overview?.can_subscribe ? 'resubscribe' : 'none'
				} as const;
			case 'spend_cap':
				return {
					variant: 'error',
					icon: CircleAlert,
					heading: m.billing_banner_spend_cap_heading(),
					body: overview?.usage_cycle_end
						? m.billing_banner_spend_cap_until({ date: formatDateShort(overview.usage_cycle_end, true) })
						: m.billing_banner_spend_cap_body(),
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
						{recoveryActionLabel(overview?.subscription?.status)}
					</Button>
				{:else if view.action === 'review_payment'}
					<Button variant="outline" size="sm" href="#billing-payment-history" data-testid="billing-status-banner-cta">
						{m.settings_paymenthistory()}
					</Button>
				{:else if view.action === 'topup' && overview?.can_topup}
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
