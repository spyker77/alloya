<script lang="ts">
	import * as m from '#lib/i18n/messages-dashboard.js';
	import type {
		SubscriptionWithPlanResponse,
		BillingPlanResponse,
		ScheduledPlanChangeResponse,
		TrialSummaryResponse
	} from '#lib/api/generated/index.js';
	import type { Runway } from '#lib/utils/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { StatusBadge } from '#lib/components/ui/status-badge/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import { SectionEmpty } from '#lib/components/ui/empty-state/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { ArrowLeftRight, ArrowRight, CreditCard, Sparkles } from '@lucide/svelte';
	import { formatDate, formatDateShort, formatNumber, formatPriceMinor } from '#lib/utils/index.js';
	import { SubscriptionStatus } from '#lib/constants.js';
	import { paysByWire, planPriceLabel, recoveryActionLabel } from './helpers';
	import { pricingTierMessages } from '#lib/i18n/lookups-website.js';
	import type { PricingTierKey } from '#lib/data/pricing.js';

	interface Props {
		subscription: SubscriptionWithPlanResponse | null;
		plan: BillingPlanResponse | null;
		trialSummary: TrialSummaryResponse | null;
		runway: Runway | null;
		canChangePlan: boolean;
		canCancelScheduledChange: boolean;
		canSubscribe: boolean;
		canCancel: boolean;
		canResume: boolean;
		scheduledChange: ScheduledPlanChangeResponse | null;
		usageCycleEnd: string | null;
		isLoading: boolean;
		isResuming: boolean;
		isCancellingScheduled: boolean;
		renewalPriceMinor: number;
		renewalCreditMinor: number;
		autopayEnabled: boolean;
		wireInvoiceTermDays: number;
		onCancelClick: () => void;
		onResumeClick: () => void;
		onCancelScheduledClick: () => void;
		onChangePlanClick: () => void;
	}

	let {
		subscription,
		plan,
		trialSummary,
		runway,
		canChangePlan,
		canCancelScheduledChange,
		canSubscribe,
		canCancel,
		canResume,
		scheduledChange,
		usageCycleEnd,
		isLoading,
		isResuming,
		isCancellingScheduled,
		renewalPriceMinor,
		renewalCreditMinor,
		autopayEnabled,
		wireInvoiceTermDays,
		onCancelClick,
		onResumeClick,
		onCancelScheduledClick,
		onChangePlanClick
	}: Props = $props();

	let isOnTrial = $derived(subscription?.status === SubscriptionStatus.TRIALING);
	let periodPrepaid = $derived(subscription !== null && new Date(subscription.current_period_start) > new Date());

	let needsPayment = $derived(canSubscribe && !canChangePlan && !isOnTrial);
	let showChangePlanAction = $derived(!isLoading && subscription !== null && (canChangePlan || canSubscribe));

	let renewsOn = $derived(
		subscription?.current_period_end &&
			subscription.status !== SubscriptionStatus.CANCELLED &&
			!subscription.cancel_at_period_end &&
			new Date(subscription.current_period_end) > new Date()
			? subscription.current_period_end
			: null
	);
	let planRunway = $derived(runway?.kind === 'plan' ? runway : null);
	let usageRenewsOn = $derived(
		usageCycleEnd &&
			subscription?.status !== SubscriptionStatus.CANCELLED &&
			(!subscription?.cancel_at_period_end ||
				(subscription.current_period_end && new Date(usageCycleEnd) < new Date(subscription.current_period_end)))
			? usageCycleEnd
			: null
	);
	let scheduledPlanName = $derived(
		scheduledChange
			? (pricingTierMessages(scheduledChange.plan.tier as PricingTierKey)?.name() ?? scheduledChange.plan.name)
			: ''
	);
	let renewalSplit = $derived.by(() => {
		if (!renewsOn || !plan || renewalPriceMinor <= 0) return null;
		if (renewalCreditMinor >= renewalPriceMinor) return m.billing_renewal_from_balance();
		if (paysByWire(subscription?.payment_provider))
			return m.billing_renewal_by_invoice({ date: formatDateShort(renewsOn, true), days: wireInvoiceTermDays });
		if (!autopayEnabled)
			return m.billing_renewal_no_autopay({
				amount: formatPriceMinor(renewalPriceMinor - renewalCreditMinor, plan.currency),
				date: formatDateShort(renewsOn, true)
			});
		if (renewalCreditMinor <= 0) return m.billing_renewal_from_card();
		return m.billing_renewal_split({
			balance: formatPriceMinor(renewalCreditMinor, plan.currency),
			card: formatPriceMinor(renewalPriceMinor - renewalCreditMinor, plan.currency)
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
			<Button variant={needsPayment ? 'default' : 'outline'} onclick={onChangePlanClick} data-testid="plan-action">
				{#if needsPayment}
					<CreditCard class="mr-2 h-4 w-4" />
					{recoveryActionLabel(subscription?.status)}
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
				<div class="space-y-1">
					<div class="flex flex-wrap items-center gap-2">
						<h3 class="text-xl font-bold">
							{pricingTierMessages(plan.tier as PricingTierKey)?.name() ?? plan.name}
						</h3>
						<StatusBadge kind="subscription" status={subscription.status} />
						{#if !plan.is_active && plan.monthly_price > 0}
							<Badge variant="secondary">{m.settings_plan_archived()}</Badge>
						{/if}
						{#if subscription.cancel_at_period_end}
							<Badge variant="warning">{m.settings_cancelatperiodend()}</Badge>
						{/if}
					</div>
					<p class="text-muted-foreground text-sm">
						{planPriceLabel(plan)}{#if renewsOn && !scheduledChange}
							&nbsp;· <span class="whitespace-nowrap"
								>{m.settings_renews_on({ date: formatDateShort(renewsOn, true) })}</span
							>
						{:else if !renewsOn && subscription.current_period_end && !scheduledChange}
							&nbsp;· <span class="whitespace-nowrap"
								>{m.settings_period_ends_on({ date: formatDateShort(subscription.current_period_end, true) })}</span
							>
						{/if}
					</p>
					{#if scheduledChange}
						<p class="text-muted-foreground mt-0.5 text-xs" data-testid="scheduled-plan-change-note">
							{m.settings_changeplan_scheduled_note({
								plan: scheduledPlanName,
								price: planPriceLabel(scheduledChange.plan),
								date: formatDateShort(scheduledChange.applies_at, true)
							})}
							{#if canCancelScheduledChange}
								<button
									type="button"
									class="text-muted-foreground hover:text-foreground focus-visible:ring-ring ml-1 rounded-sm underline underline-offset-4 focus:outline-none focus-visible:ring-2 disabled:opacity-60"
									disabled={isCancellingScheduled}
									onclick={onCancelScheduledClick}
								>
									{m.settings_changeplan_scheduled_cancel()}
								</button>
							{/if}
						</p>
					{/if}
					{#if periodPrepaid && subscription.status === SubscriptionStatus.ACTIVE}
						<p class="text-muted-foreground mt-0.5 text-xs">{m.settings_changeplan_prepaid()}</p>
					{/if}
					{#if scheduledChange && subscription.cancel_at_period_end && subscription.current_period_end}
						<p class="text-muted-foreground mt-0.5 text-xs">
							{m.settings_subscription_ends_on({ date: formatDateShort(subscription.current_period_end, true) })}
						</p>
					{/if}
					{#if renewalSplit}
						<p
							class="mt-0.5 text-xs {!autopayEnabled &&
							!paysByWire(subscription?.payment_provider) &&
							renewalCreditMinor < renewalPriceMinor
								? 'text-warning-700'
								: 'text-muted-foreground'}"
						>
							{renewalSplit}
						</p>
					{/if}
					{#if subscription.next_retry_at && !subscription.cancel_at_period_end && subscription.status !== SubscriptionStatus.CANCELLED}
						<p class="text-warning-700 mt-0.5 text-xs">
							{m.billing_next_retry({ date: formatDate(subscription.next_retry_at) })}
						</p>
					{/if}
				</div>

				<div class="grid gap-3 {planRunway ? '@xl:grid-cols-3' : '@xl:grid-cols-2'}">
					{#if planRunway}
						<div class="bg-muted/30 rounded-xl p-4">
							<p class="text-muted-foreground text-xs">{m.settings_plan_remaining()}</p>
							<p class="mt-1 text-lg font-semibold" class:text-error-700={!planRunway.bundleAvailable}>
								{formatNumber(planRunway.remainingMinutes)}
							</p>
							{#if usageRenewsOn}
								<p class="text-muted-foreground mt-1 text-xs">
									{m.billing_usage_cycle_ends_on({ date: formatDateShort(usageRenewsOn, true) })}
								</p>
							{/if}
						</div>
					{/if}
					<div class="bg-muted/30 rounded-xl p-4">
						<p class="text-muted-foreground text-xs">{m.settings_includedminutes()}</p>
						<p class="mt-1 text-lg font-semibold">{formatNumber(plan.included_minutes)}</p>
					</div>
					<div class="bg-muted/30 rounded-xl p-4">
						<p class="text-muted-foreground text-xs">{m.settings_overagerate()}</p>
						<p class="mt-1 text-lg font-semibold">
							{formatPriceMinor(plan.price_per_extra_minute, plan.currency)}{m.settings_perminute()}
						</p>
					</div>
				</div>

				{#if canCancel}
					<div class="border-border/60 border-t pt-3 text-right">
						<button
							type="button"
							class="text-muted-foreground hover:text-error-700 focus-visible:ring-ring rounded-sm text-xs underline-offset-4 hover:underline focus:outline-none focus-visible:ring-2 pointer-coarse:min-h-11"
							onclick={onCancelClick}
						>
							{m.settings_cancelsubscription()}
						</button>
					</div>
				{:else if canResume}
					<div class="border-border/60 border-t pt-3 text-right">
						<Button variant="outline" size="sm" onclick={onResumeClick} disabled={isResuming}>
							{#if isResuming}<Spinner size="sm" class="mr-2" />{/if}
							{m.settings_resumesubscription()}
						</Button>
					</div>
				{/if}
			</div>
		{:else}
			<SectionEmpty icon={Sparkles} title={m.settings_nosubscription()} description={m.settings_nosubscriptiondesc()}>
				<Button variant="default" class="mt-4" href="/pricing">
					{m.settings_viewpricing()}
					<ArrowRight class="ml-2 h-4 w-4" />
				</Button>
			</SectionEmpty>
		{/if}
	</CardContent>
</Card>
