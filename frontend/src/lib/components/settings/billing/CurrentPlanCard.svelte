<script lang="ts">
	import * as m from '$lib/i18n/messages-dashboard';
	import type { SubscriptionWithPlanResponse, BillingPlanResponse, TrialSummaryResponse } from '$lib/api/generated';
	import type { Runway } from '$lib/utils';
	import { Badge } from '$lib/components/ui/badge';
	import { StatusBadge } from '$lib/components/ui/status-badge';
	import { Button } from '$lib/components/ui/button';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { SectionEmpty } from '$lib/components/ui/empty-state';
	import { Spinner } from '$lib/components/ui/spinner';
	import { ArrowLeftRight, CreditCard, ExternalLink, Sparkles } from 'lucide-svelte';
	import { formatCostMajor, formatCostMinor, formatDateShort, formatNumber, minorToMajor } from '$lib/utils';
	import { SubscriptionStatus } from '$lib/constants';
	import { hasLapsed as isLapsed } from './helpers';
	import { pricingTierMessages } from '$lib/i18n/lookups-website';
	import type { PricingTierKey } from '$lib/data/pricing';

	interface Props {
		subscription: SubscriptionWithPlanResponse | null;
		plan: BillingPlanResponse | null;
		trialSummary: TrialSummaryResponse | null;
		runway: Runway | null;
		blocked: boolean;
		isLoading: boolean;
		isResuming: boolean;
		renewalPriceMinor: number;
		renewalCreditMinor: number;
		autopayEnabled: boolean;
		onCancelClick: () => void;
		onResumeClick: () => void;
		onChangePlanClick: () => void;
	}

	let {
		subscription,
		plan,
		trialSummary,
		runway,
		blocked,
		isLoading,
		isResuming,
		renewalPriceMinor,
		renewalCreditMinor,
		autopayEnabled,
		onCancelClick,
		onResumeClick,
		onChangePlanClick
	}: Props = $props();

	let isOnTrial = $derived(subscription?.status === SubscriptionStatus.TRIALING);

	let hasLapsed = $derived(isLapsed(subscription?.status));
	let canChangePlan = $derived(
		subscription?.status === SubscriptionStatus.ACTIVE || hasLapsed || (isOnTrial && trialSummary !== null)
	);
	let showChangePlanAction = $derived(
		!isLoading && subscription !== null && canChangePlan && (plan !== null || isOnTrial || hasLapsed)
	);

	let isYearly = $derived(subscription?.billing_interval === 'yearly');
	let renewsOn = $derived(
		subscription?.current_period_end &&
			!subscription.cancel_at_period_end &&
			new Date(subscription.current_period_end) > new Date()
			? subscription.current_period_end
			: null
	);
	let planRunway = $derived(runway?.kind === 'plan' ? runway : null);
	let renewalSplit = $derived.by(() => {
		if (!renewsOn || renewalPriceMinor <= 0) return null;
		if (renewalCreditMinor >= renewalPriceMinor)
			return m.billing_renewal_from_balance({ amount: formatCostMinor(renewalPriceMinor, 'RUB', 0) });
		if (!autopayEnabled) return null;
		if (renewalCreditMinor <= 0)
			return m.billing_renewal_from_card({ amount: formatCostMinor(renewalPriceMinor, 'RUB', 0) });
		const balanceRubles = Math.round(renewalCreditMinor / 100);
		const priceRubles = Math.round(renewalPriceMinor / 100);
		return m.billing_renewal_split({
			balance: formatCostMinor(balanceRubles * 100, 'RUB', 0),
			card: formatCostMinor((priceRubles - balanceRubles) * 100, 'RUB', 0)
		});
	});
</script>

<Card>
	<CardHeader
		class={showChangePlanAction
			? 'flex-col items-stretch gap-3 space-y-0 sm:flex-row sm:items-start sm:justify-between'
			: ''}
	>
		<div class="space-y-1.5">
			<CardTitle>{m.settings_currentplan()}</CardTitle>
			<CardDescription>{m.settings_currentplandesc()}</CardDescription>
		</div>
		{#if showChangePlanAction}
			<Button variant={hasLapsed ? 'default' : 'outline'} onclick={onChangePlanClick} data-testid="plan-action">
				{#if hasLapsed}
					<CreditCard class="mr-2 h-4 w-4" />
					{m.settings_resubscribe()}
				{:else}
					<ArrowLeftRight class="mr-2 h-4 w-4" />
					{m.settings_changeplan()}
				{/if}
			</Button>
		{/if}
	</CardHeader>
	<CardContent>
		{#if isLoading}
			<div class="flex items-center justify-center py-12">
				<Spinner size="lg" />
			</div>
		{:else if isOnTrial && trialSummary}
			<div class="space-y-6" data-testid="billing-trial-panel">
				<div class="flex flex-wrap items-center gap-3">
					<h3 class="text-xl font-bold">{m.settings_trial_plan_name()}</h3>
					<StatusBadge kind="subscription" status={SubscriptionStatus.TRIALING} />
				</div>

				<div class="grid gap-3 @xl:grid-cols-2">
					<div class="bg-muted/30 rounded-xl p-4">
						<p class="text-muted-foreground text-xs">{m.settings_trial_remaining()}</p>
						<p class="mt-1 text-lg font-semibold" class:text-error-700={trialSummary.at_cap}>
							{formatNumber(trialSummary.remaining_minutes)}
						</p>
					</div>
					<div class="bg-muted/30 rounded-xl p-4">
						<p class="text-muted-foreground text-xs">{m.settings_includedminutes()}</p>
						<p class="mt-1 text-lg font-semibold">{formatNumber(trialSummary.included_minutes)}</p>
					</div>
				</div>
			</div>
		{:else if subscription && plan}
			<div class="space-y-6">
				<!-- Plan header -->
				<div class="space-y-1">
					<div class="flex flex-wrap items-center gap-2">
						<h3 class="text-xl font-bold">
							{pricingTierMessages(plan.tier as PricingTierKey)?.name() ?? plan.name}
						</h3>
						{#if blocked && subscription.status === SubscriptionStatus.ACTIVE}
							<Badge variant="warning">{m.settings_awaiting_payment()}</Badge>
						{:else}
							<StatusBadge kind="subscription" status={subscription.status} />
						{/if}
						{#if subscription.cancel_at_period_end}
							<Badge variant="warning">{m.settings_cancelatperiodend()}</Badge>
						{/if}
					</div>
					<p class="text-muted-foreground text-sm">
						{formatCostMajor(
							minorToMajor(isYearly ? plan.yearly_price : plan.monthly_price),
							plan.currency,
							0
						)}{isYearly ? m.settings_peryear() : m.settings_permonth()}{#if renewsOn}
							{` · ${m.settings_renews_on({ date: formatDateShort(renewsOn, true) })}`}
						{/if}
					</p>
					{#if renewalSplit}
						<p class="text-muted-foreground mt-0.5 text-xs">{renewalSplit}</p>
					{/if}
				</div>

				<div class="grid gap-3 {planRunway ? '@xl:grid-cols-3' : '@xl:grid-cols-2'}">
					{#if planRunway}
						<div class="bg-muted/30 rounded-xl p-4">
							<p class="text-muted-foreground text-xs">{m.settings_plan_remaining()}</p>
							<p class="mt-1 text-lg font-semibold" class:text-error-700={planRunway.bundleExhausted}>
								{formatNumber(planRunway.remainingMinutes)}
							</p>
						</div>
					{/if}
					<div class="bg-muted/30 rounded-xl p-4">
						<p class="text-muted-foreground text-xs">{m.settings_includedminutes()}</p>
						<p class="mt-1 text-lg font-semibold">{formatNumber(plan.included_minutes)}</p>
					</div>
					<div class="bg-muted/30 rounded-xl p-4">
						<p class="text-muted-foreground text-xs">{m.settings_overagerate()}</p>
						<p class="mt-1 text-lg font-semibold">
							{formatCostMajor(minorToMajor(plan.price_per_extra_minute), plan.currency)}{m.settings_perminute()}
						</p>
					</div>
				</div>

				<!-- Cancel link: muted, bottom — last thing the eye lands on -->
				{#if subscription.status === SubscriptionStatus.ACTIVE && !subscription.cancel_at_period_end}
					<div class="border-border/60 border-t pt-3 text-right">
						<button
							type="button"
							class="text-muted-foreground hover:text-error-700 focus-visible:ring-ring rounded-sm text-xs underline-offset-4 hover:underline focus:outline-none focus-visible:ring-2 pointer-coarse:min-h-11"
							onclick={onCancelClick}
						>
							{m.settings_cancelsubscription()}
						</button>
					</div>
				{:else if subscription.status === SubscriptionStatus.ACTIVE && subscription.cancel_at_period_end}
					<!-- Undoing a cancellation is the revenue-saving action, so it gets a real button. -->
					<div class="border-border/60 border-t pt-3 text-right">
						<Button variant="outline" size="sm" onclick={onResumeClick} disabled={isResuming}>
							{#if isResuming}<Spinner size="sm" class="mr-2" />{/if}
							{m.settings_resumesubscription()}
						</Button>
					</div>
				{/if}
			</div>
		{:else}
			<!-- No subscription -->
			<SectionEmpty icon={Sparkles} title={m.settings_nosubscription()} description={m.settings_nosubscriptiondesc()}>
				<Button variant="default" class="mt-4" href="/pricing" target="_blank" rel="noopener noreferrer">
					<ExternalLink class="mr-2 h-4 w-4" />
					{m.settings_viewpricing()}
				</Button>
			</SectionEmpty>
		{/if}
	</CardContent>
</Card>
