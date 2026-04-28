<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import type { SubscriptionWithPlanResponse, BillingPlanResponse, TrialSummaryResponse } from '$lib/api/generated';
	import { Badge } from '$lib/components/ui/badge';
	import { Button } from '$lib/components/ui/button';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Spinner } from '$lib/components/ui/spinner';
	import { ArrowLeftRight, ExternalLink, Sparkles } from 'lucide-svelte';
	import { formatCost, formatDateShort, formatNumber, minorToMajor } from '$lib/utils';
	import { getStatusBadgeVariant, SubscriptionStatus } from '$lib/constants';
	import { subscriptionStatusLabel, pricingTierMessages } from '$lib/i18n/lookups';
	import type { PricingTierKey } from '$lib/data/pricing';

	interface Props {
		subscription: SubscriptionWithPlanResponse | null;
		plan: BillingPlanResponse | null;
		trialSummary: TrialSummaryResponse | null;
		isLoading: boolean;
		onCancelClick: () => void;
		onChangePlanClick: () => void;
	}

	let { subscription, plan, trialSummary, isLoading, onCancelClick, onChangePlanClick }: Props = $props();

	let isOnTrial = $derived(subscription?.status === SubscriptionStatus.TRIALING);
	let showChangePlanAction = $derived(
		!isLoading && subscription !== null && (plan !== null || (isOnTrial && trialSummary !== null))
	);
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
			<Button variant="outline" onclick={onChangePlanClick}>
				<ArrowLeftRight class="mr-2 h-4 w-4" />
				{m.settings_changeplan()}
			</Button>
		{/if}
	</CardHeader>
	<CardContent>
		{#if isLoading}
			<div class="flex items-center justify-center py-12">
				<Spinner size="lg" />
			</div>
		{:else if isOnTrial && trialSummary}
			<!-- TRIALING — usage meter instead of the regular plan card.
				 The trial is purely minute-bounded (no wall-clock expiry),
				 so we render "used / included" and a subscribe CTA. The
				 regular plan card would show "0 ₽/month" which is accurate
				 but uninformative. -->
			<div class="space-y-6" data-testid="billing-trial-panel">
				<div class="flex flex-wrap items-center gap-3">
					<h3 class="text-xl font-bold">{trialSummary.plan_name}</h3>
					<Badge variant={getStatusBadgeVariant(subscription?.status ?? 'trialing')}>
						{subscriptionStatusLabel(subscription?.status ?? 'trialing')}
					</Badge>
				</div>

				<div class="bg-muted/30 rounded-xl p-4">
					<div class="grid gap-4 md:grid-cols-2">
						<div class="flex items-center justify-between py-1">
							<span class="text-muted-foreground text-sm">{m.settings_includedminutes()}</span>
							<span class="font-medium">{formatNumber(trialSummary.included_minutes)}</span>
						</div>
						<div class="flex items-center justify-between py-1">
							<span class="text-muted-foreground text-sm">{m.settings_trial_remaining()}</span>
							<span class="font-medium" class:text-error={trialSummary.at_cap}>
								{formatNumber(trialSummary.remaining_minutes)}
							</span>
						</div>
					</div>
				</div>
			</div>
		{:else if subscription && plan}
			<!--
				Active-subscription layout: header (name + status + change-plan
				action) → two metric tiles (included minutes, overage rate) →
				muted footer link for cancel. Monthly price + renewal date
				live in the header subtitle so the card has a single visual
				hierarchy instead of two grey boxes repeating info. Cancel is
				a text-link at the bottom, not a top-right button, because
				destructive actions shouldn't dominate a status card.
			-->
			<div class="space-y-6">
				<!-- Plan header -->
				<div class="space-y-1">
					<div class="flex flex-wrap items-center gap-2">
						<h3 class="text-xl font-bold">
							{pricingTierMessages(plan.tier as PricingTierKey).name()}
						</h3>
						<Badge variant={getStatusBadgeVariant(subscription.status)}>
							{subscriptionStatusLabel(subscription.status)}
						</Badge>
						{#if subscription.cancel_at_period_end}
							<Badge variant="warning">{m.settings_cancelatperiodend()}</Badge>
						{/if}
					</div>
					<p class="text-muted-foreground text-sm">
						{formatCost(
							minorToMajor(plan.monthly_price),
							plan.currency,
							0
						)}{m.settings_permonth()}{#if subscription.current_period_end && !subscription.cancel_at_period_end}
							{` · ${m.settings_renews_on({ date: formatDateShort(subscription.current_period_end, true) })}`}
						{/if}
					</p>
				</div>

				<!-- Metric tiles: plan-fixed attributes -->
				<div class="grid gap-3 sm:grid-cols-2">
					<div class="bg-muted/30 rounded-xl p-4">
						<p class="text-muted-foreground text-xs">{m.settings_includedminutes()}</p>
						<p class="mt-1 text-lg font-semibold">{formatNumber(plan.included_minutes)}</p>
					</div>
					<div class="bg-muted/30 rounded-xl p-4">
						<p class="text-muted-foreground text-xs">{m.settings_overagerate()}</p>
						<p class="mt-1 text-lg font-semibold">
							{formatCost(minorToMajor(plan.price_per_extra_minute), plan.currency)}{m.settings_perminute()}
						</p>
					</div>
				</div>

				<!-- Cancel link: muted, bottom — last thing the eye lands on -->
				{#if subscription.status === SubscriptionStatus.ACTIVE && !subscription.cancel_at_period_end}
					<div class="border-border/60 border-t pt-3 text-right">
						<button
							type="button"
							class="text-muted-foreground hover:text-destructive focus-visible:ring-ring rounded text-xs underline-offset-4 hover:underline focus:outline-none focus-visible:ring-2"
							onclick={onCancelClick}
						>
							{m.settings_cancelsubscription()}
						</button>
					</div>
				{/if}
			</div>
		{:else}
			<!-- No subscription -->
			<div class="text-muted-foreground py-12 text-center">
				<Sparkles class="mx-auto mb-4 h-12 w-12 opacity-50" strokeWidth={1.5} />
				<p class="font-medium">{m.settings_nosubscription()}</p>
				<p class="mt-1 text-sm">{m.settings_nosubscriptiondesc()}</p>
				<Button variant="default" class="mt-4" onclick={() => window.open('/pricing', '_blank')}>
					<ExternalLink class="mr-2 h-4 w-4" />
					{m.settings_viewpricing()}
				</Button>
			</div>
		{/if}
	</CardContent>
</Card>
