<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import type { Runway } from '$lib/utils';
	import { Card, CardContent, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Button } from '$lib/components/ui/button';
	import { Gauge, Hourglass, Wallet } from 'lucide-svelte';
	import { formatCostMinor, formatNumber } from '$lib/utils';
	import { translateKey } from '$lib/i18n/lookups-dashboard';
	import { REGION } from '$lib/region';

	interface Props {
		runway: Runway | null;
		pending: boolean;
		blocked: boolean;
		blockedKey: string | null;
	}

	let { runway, pending, blocked, blockedKey }: Props = $props();

	const LOW_MINUTES_PCT = 20; // amber while the bar is still wide enough to read

	const view = $derived.by(() => {
		if (!runway) return null;
		const onBalance = runway.kind === 'plan' && (runway.bundleExhausted || runway.pastDue);

		const base = onBalance
			? {
					title: m.dashboard_runway_title_balance(),
					icon: Wallet,
					value: formatCostMinor(runway.balanceMinor, REGION.DEFAULT_CURRENCY, 2),
					bar: false
				}
			: {
					title: runway.kind === 'trial' ? m.dashboard_runway_title_trial() : m.dashboard_runway_title_minutes(),
					icon: runway.kind === 'trial' ? Hourglass : Gauge,
					value: m.dashboard_runway_minutes_value({ minutes: formatNumber(runway.remainingMinutes) }),
					// At zero the bar is a flat empty track that reads as broken, and the caption already says it.
					bar: runway.includedMinutes > 0 && !blocked
				};

		// The server decides whether calls are refused, and names the reason it refused on.
		if (blocked) {
			const caption = blockedKey ? translateKey(blockedKey) : m.dashboard_runway_blocked();
			// Trial at cap: TrialBanner is non-dismissible there and carries the same action.
			return {
				...base,
				caption,
				tone: 'error',
				cta: runway.kind === 'plan' && blockedKey !== 'billing_blocked_payment_pending'
			};
		}
		if (runway.pastDue) {
			return { ...base, caption: m.dashboard_runway_past_due_balance(), tone: 'warning', cta: true };
		}
		if (onBalance && runway.balanceLow) {
			return { ...base, caption: m.dashboard_runway_balance_low(), tone: 'warning', cta: true };
		}
		// A rental shortfall does not stop calls, so it never takes the value slot — it rides the caption.
		if (runway.rentalAtRisk) {
			return { ...base, caption: m.dashboard_runway_rental_at_risk(), tone: 'warning', cta: false };
		}
		if (onBalance) {
			return { ...base, caption: m.dashboard_runway_on_balance(), tone: 'muted', cta: false };
		}
		if (runway.remainingPct <= LOW_MINUTES_PCT) {
			return { ...base, caption: m.dashboard_runway_low(), tone: 'warning', cta: false };
		}
		return { ...base, caption: m.dashboard_runway_ok(), tone: 'muted', cta: false };
	});

	const captionClass = $derived(
		view?.tone === 'error' ? 'text-error-700' : view?.tone === 'warning' ? 'text-warning-700' : 'text-muted-foreground'
	);
	const barFill = $derived(runway && runway.remainingPct <= LOW_MINUTES_PCT ? 'bg-warning' : 'bg-success');
</script>

{#if pending}
	<Card
		class="relative"
		data-testid="dashboard-runway-card"
		data-kind="loading"
		role="status"
		aria-label={mShared.aria_loading()}
	>
		<CardHeader class="flex flex-row items-center justify-between space-y-0 pb-2">
			<CardTitle class="text-sm font-medium">
				<span class="skeleton-shimmer block h-5 w-24 rounded-sm" aria-hidden="true"></span>
			</CardTitle>
			<span class="skeleton-shimmer block h-4 w-4 rounded-sm" aria-hidden="true"></span>
		</CardHeader>
		<CardContent class="flex items-end justify-between gap-4">
			<div class="min-w-0 flex-1">
				<div class="skeleton-shimmer h-8 w-32 rounded-sm" aria-hidden="true"></div>
				<div class="skeleton-shimmer mt-1 h-4 w-48 max-w-full rounded-sm" aria-hidden="true"></div>
				<div class="bg-muted mt-3 h-1 w-full overflow-hidden rounded-full" aria-hidden="true"></div>
			</div>
		</CardContent>
	</Card>
{:else if runway && view}
	{@const Icon = view.icon}
	<Card
		interactive={!view.cta}
		class="relative"
		data-testid="dashboard-runway-card"
		data-kind={runway.kind}
		data-tone={view.tone}
	>
		<CardHeader class="flex flex-row items-center justify-between space-y-0 pb-2">
			<CardTitle class="text-sm font-medium">
				{#if view.cta}
					{view.title}
				{:else}
					<a
						href="/dashboard/settings?tab=billing"
						data-sveltekit-preload-data="hover"
						data-testid="runway-billing-link"
						class="focus-visible:ring-ring rounded-sm after:absolute after:inset-0 focus-visible:ring-2 focus-visible:outline-none"
					>
						{view.title}
					</a>
				{/if}
			</CardTitle>
			<Icon class="text-muted-foreground h-4 w-4" aria-hidden="true" />
		</CardHeader>
		<CardContent class="flex items-end justify-between gap-4">
			<div class="min-w-0 flex-1">
				<p class="text-2xl font-bold">{view.value}</p>
				<p class="mt-1 text-xs {captionClass}">{view.caption}</p>
				{#if view.bar}
					<div
						class="bg-muted mt-3 h-1 w-full overflow-hidden rounded-full"
						role="progressbar"
						aria-valuemin={0}
						aria-valuemax={100}
						aria-valuenow={runway.remainingPct}
						aria-valuetext={m.dashboard_runway_bar_a11y({
							remaining: formatNumber(runway.remainingMinutes),
							included: formatNumber(runway.includedMinutes)
						})}
					>
						<div
							class="progress-animated h-full w-full origin-left rounded-full {barFill}"
							style:transform="scaleX({runway.remainingPct / 100})"
						></div>
					</div>
				{/if}
			</div>
			{#if view.cta}
				<!-- A spend cap is not fixed by paying: send them to the control that actually lifts it. -->
				{@const isCap = blockedKey === 'billing_blocked_spend_cap'}
				<Button
					variant={blocked ? 'default' : 'outline'}
					size="sm"
					href={isCap ? '/dashboard/settings?tab=billing#billing-spend-cap' : '/dashboard/settings?tab=billing'}
					data-testid="runway-cta"
				>
					{isCap ? m.billing_banner_cta_adjust_cap() : m.dashboard_runway_topup_cta()}
				</Button>
			{/if}
		</CardContent>
	</Card>
{/if}
