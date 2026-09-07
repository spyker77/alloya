<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { changePlan, listPlans, previewChangePlan, subscribe } from '$lib/api/generated';
	import { reachGoal, MetrikaGoal } from '$lib/utils/metrika';
	import { untrack } from 'svelte';
	import type { BillingPlanResponse, BillingIntervalEnum, PaymentProviderEnum } from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { SavingsBadge } from '$lib/components/ui/savings-badge';
	import { Badge } from '$lib/components/ui/badge';
	import { Button } from '$lib/components/ui/button';
	import { Dialog } from '$lib/components/ui/dialog';
	import { SegmentedControl } from '$lib/components/ui/segmented-control';
	import { Spinner } from '$lib/components/ui/spinner';
	import { formatCostMinor, formatPriceMinor, getErrorMessage, minorToMajor, monthlyEquivalentMinor } from '$lib/utils';
	import { createResource } from '$lib/utils/resource.svelte';
	import { BillingInterval, PlanChangeDirection, SubscriptionStatus } from '$lib/constants';
	import { monthlyEquivalentLabel, planPeriodPrice, planPriceLabel } from './helpers';
	import { pricingTierMessages } from '$lib/i18n/lookups-website';
	import type { PricingTierKey } from '$lib/data/pricing';
	import TierCard from '$lib/components/website/TierCard.svelte';

	interface Props {
		open: boolean;
		currentPlan: BillingPlanResponse | null;
		currentBillingInterval: BillingIntervalEnum | null;
		subscriptionStatus: string | null;
		cancelAtPeriodEnd: boolean;
		canChangePlan: boolean;
		cardProvider: PaymentProviderEnum;
		onChanged: () => Promise<void> | void;
	}

	let {
		open = $bindable(),
		currentPlan,
		currentBillingInterval,
		subscriptionStatus,
		cancelAtPeriodEnd,
		canChangePlan,
		cardProvider,
		onChanged
	}: Props = $props();

	const needsCheckout = $derived(!canChangePlan);
	const isTrial = $derived(subscriptionStatus === SubscriptionStatus.TRIALING);

	let plans = $state<BillingPlanResponse[]>([]);
	let isLoading = $state(false);
	let billingInterval = $state<BillingIntervalEnum>('monthly');
	let submittingPlanId = $state<string | null>(null);
	let pendingPlan = $state<BillingPlanResponse | null>(null);
	const previewBody = $derived(
		pendingPlan && !needsCheckout ? { new_plan_id: pendingPlan.id, billing_interval: billingInterval } : null
	);
	const previewRequest = createResource(
		async (signal) => {
			if (!previewBody) return null;
			return previewChangePlan({ body: previewBody, signal, throwOnError: true });
		},
		{ toast: true }
	);
	const preview = $derived(previewRequest.data);
	const previewLoading = $derived(previewRequest.isLoading);

	let plansAttempted = $state(false);

	$effect(() => {
		if (!open) {
			plansAttempted = false;
			return;
		}
		billingInterval = currentBillingInterval ?? 'monthly';
		if (plans.length === 0 && !isLoading && !plansAttempted) void load();
	});

	async function load() {
		plansAttempted = true;
		isLoading = true;
		try {
			plans = await listPlans({ throwOnError: true });
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			isLoading = false;
		}
	}

	function priceForInterval(plan: BillingPlanResponse): number {
		return billingInterval === BillingInterval.YEARLY ? monthlyEquivalentMinor(plan.yearly_price) : plan.monthly_price;
	}

	function isCurrent(plan: BillingPlanResponse): boolean {
		if (needsCheckout) return false;
		return plan.id === currentPlan?.id && billingInterval === currentBillingInterval;
	}

	function tierDisplayName(plan: BillingPlanResponse): string {
		const msgs = pricingTierMessages(plan.tier as PricingTierKey);
		return msgs?.name() ?? plan.name;
	}

	$effect(() => {
		const requested = previewBody;
		untrack(() => {
			if (requested) void previewRequest.run();
		});
		return () => previewRequest.reset();
	});

	let previewAmount = $derived(
		preview ? formatCostMinor(preview.net_charge || preview.net_credit, preview.currency, 2) : ''
	);
	let previewShortfall = $derived(preview ? formatCostMinor(preview.shortfall, preview.currency, 2) : '');

	let dialogTitle = $derived(
		pendingPlan
			? m.settings_changeplan_confirm_title()
			: needsCheckout && !isTrial
				? m.settings_resubscribe_title()
				: m.settings_changeplan_title()
	);

	async function handleConfirm() {
		if (!pendingPlan) return;
		submittingPlanId = pendingPlan.id;
		try {
			if (needsCheckout) {
				const origin = window.location.origin;
				const resp = await subscribe({
					body: {
						plan_id: pendingPlan.id,
						payment_provider: cardProvider,
						billing_interval: billingInterval,
						success_url: `${origin}/dashboard/settings?tab=billing&checkout=success`,
						fail_url: `${origin}/dashboard/settings?tab=billing&checkout=fail`
					},
					throwOnError: true
				});
				if (resp.redirect_url) {
					window.location.href = resp.redirect_url;
					return;
				}
				toast.error(m.settings_changeplan_no_redirect());
				return;
			} else {
				await changePlan({
					body: { new_plan_id: pendingPlan.id, billing_interval: billingInterval },
					throwOnError: true
				});
				toast.success(m.settings_changeplan_success());
				reachGoal(MetrikaGoal.PlanChanged);
			}
			pendingPlan = null;
			open = false;
			await onChanged();
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			submittingPlanId = null;
		}
	}
</script>

<Dialog
	bind:open
	title={dialogTitle}
	class={pendingPlan ? 'max-w-md' : 'max-w-5xl'}
	onOpenChange={(o) => {
		if (!o) pendingPlan = null;
	}}
>
	{#snippet description()}
		{#if pendingPlan}
			{m.settings_changeplan_confirm_description()}
		{:else if needsCheckout && !isTrial}
			{m.settings_resubscribe_description()}
		{:else}
			{m.settings_changeplan_description()}
		{/if}
	{/snippet}

	{#if pendingPlan}
		<div class="space-y-4">
			<div class="bg-muted/30 divide-border/40 divide-y rounded-xl">
				{#if currentPlan && currentBillingInterval && !needsCheckout}
					<div class="flex items-center justify-between gap-3 p-3">
						<span class="text-muted-foreground text-xs tracking-wide uppercase">
							{m.settings_changeplan_current_label()}
						</span>
						<span class="text-muted-foreground text-right text-sm">
							{tierDisplayName(currentPlan)} — {planPriceLabel(currentPlan, currentBillingInterval)}
						</span>
					</div>
				{/if}
				<div class="flex items-center justify-between gap-3 p-3">
					<span class="text-primary text-xs font-semibold tracking-wide uppercase">
						{m.settings_changeplan_new_label()}
					</span>
					<div class="text-right">
						<p class="text-foreground text-sm font-semibold">
							{tierDisplayName(pendingPlan)} — {planPriceLabel(pendingPlan, billingInterval)}
						</p>
						{#if billingInterval === BillingInterval.YEARLY}
							<p class="text-muted-foreground mt-1 text-xs">
								{monthlyEquivalentLabel(pendingPlan)}
							</p>
						{/if}
					</div>
				</div>
			</div>
			{#if preview}
				<dl class="space-y-2 text-sm" data-testid="plan-change-quote">
					<div class="flex justify-between gap-3">
						<dt class="text-muted-foreground">
							{preview.interval_changed
								? m.settings_changeplan_quote_new_period()
								: m.settings_changeplan_quote_service()}
						</dt>
						<dd class="text-right tabular-nums">{formatCostMinor(preview.new_prorated_cost, preview.currency, 2)}</dd>
					</div>
					<div class="flex justify-between gap-3">
						<dt class="text-muted-foreground">{m.settings_changeplan_quote_credit()}</dt>
						<dd class="text-right tabular-nums">
							{formatCostMinor(preview.credit_for_remaining, preview.currency, 2)}
						</dd>
					</div>
					<div class="border-border/60 flex justify-between gap-3 border-t pt-2 font-medium">
						<dt>{preview.net_credit > 0 ? m.settings_changeplan_quote_refill() : m.settings_changeplan_quote_due()}</dt>
						<dd class="text-right tabular-nums">{previewAmount}</dd>
					</div>
				</dl>
			{/if}
			{#if cancelAtPeriodEnd && !needsCheckout}
				<p class="text-warning-700 text-sm" data-testid="plan-change-resumes-renewal">
					{m.settings_changeplan_resumes_renewal()}
				</p>
			{/if}
			{#if needsCheckout}
				<p class="text-muted-foreground text-sm">
					{isTrial ? m.settings_changeplan_narrative_trial() : m.settings_changeplan_narrative_lapsed()}
				</p>
			{:else if previewLoading}
				<p class="text-muted-foreground text-sm">{m.settings_changeplan_preview_loading()}</p>
			{:else if preview?.requires_topup}
				<p class="text-error-700 text-sm">
					{m.settings_changeplan_preview_shortfall({ amount: previewShortfall })}
				</p>
			{:else if preview?.direction === PlanChangeDirection.UPGRADE}
				<p class="text-muted-foreground text-sm">
					{m.settings_changeplan_preview_debit({ amount: previewAmount })}
				</p>
			{:else if preview?.direction === PlanChangeDirection.DOWNGRADE}
				<p class="text-muted-foreground text-sm">
					{m.settings_changeplan_preview_credit({ amount: previewAmount })}
				</p>
				{#if !preview.interval_changed}
					<p class="text-muted-foreground text-xs">{m.billing_downgrade_bundle_hint()}</p>
				{/if}
			{:else if preview === null}
				<p class="text-error-700 text-sm">{m.settings_changeplan_preview_failed()}</p>
			{/if}
		</div>
	{:else}
		<div class="space-y-4">
			<div class="flex flex-col items-center gap-3">
				<div class="grid w-full max-w-2xl grid-cols-1 items-center gap-3 sm:grid-cols-[1fr_auto_1fr]">
					<SegmentedControl
						class="sm:col-start-2"
						segments={[
							{ id: 'monthly', label: m.website_pricing_toggle_monthly() },
							{ id: 'yearly', label: m.website_pricing_toggle_annual() }
						]}
						value={billingInterval}
						onchange={(id) => (billingInterval = id as BillingIntervalEnum)}
					/>
					<SavingsBadge
						text={m.website_pricing_tier_annual_note({ form: 'short' })}
						class="hidden justify-self-start sm:inline-flex"
					/>
				</div>
				<SavingsBadge text={m.website_pricing_tier_annual_note({ form: 'full' })} class="flex sm:hidden" />
			</div>

			{#if isLoading}
				<div class="flex items-center justify-center py-12">
					<Spinner size="lg" />
				</div>
			{:else}
				<div class="mx-auto mt-4 grid max-w-5xl grid-cols-[repeat(auto-fit,minmax(min(100%,19rem),1fr))] gap-6">
					{#each plans as plan (plan.id)}
						{@const current = isCurrent(plan)}
						<TierCard
							tierKey={plan.tier as PricingTierKey}
							price={minorToMajor(priceForInterval(plan))}
							currency={plan.currency}
							includedMinutes={plan.included_minutes}
							overageRatePerMinute={minorToMajor(plan.price_per_extra_minute)}
							highlighted={current}
						>
							{#snippet badge()}
								{#if current}
									<Badge variant="secondary">{m.settings_changeplan_current()}</Badge>
								{/if}
							{/snippet}
							{#snippet action()}
								{#if billingInterval === BillingInterval.YEARLY}
									<p class="text-muted-foreground mb-3 text-center text-xs">
										{m.website_pricing_tier_annual_total({
											amount: formatPriceMinor(plan.yearly_price, plan.currency)
										})}
									</p>
								{/if}
								<Button
									class="w-full"
									variant={current ? 'outline' : 'default'}
									disabled={current || submittingPlanId !== null}
									onclick={() => (pendingPlan = plan)}
								>
									{current ? m.settings_changeplan_current() : m.settings_changeplan_select()}
								</Button>
							{/snippet}
						</TierCard>
					{/each}
				</div>
			{/if}
		</div>
	{/if}

	{#snippet footer()}
		{#if pendingPlan}
			<Button variant="outline" onclick={() => (pendingPlan = null)} disabled={submittingPlanId !== null}>
				{m.common_cancel()}
			</Button>
			<Button
				onclick={handleConfirm}
				disabled={submittingPlanId !== null ||
					(!needsCheckout && (previewLoading || preview === null || preview.requires_topup))}
			>
				{#if submittingPlanId}<Spinner size="sm" class="mr-2" />{/if}
				{needsCheckout && pendingPlan
					? m.settings_changeplan_pay({
							amount: formatCostMinor(planPeriodPrice(pendingPlan, billingInterval), pendingPlan.currency, 2)
						})
					: m.common_confirm()}
			</Button>
		{/if}
	{/snippet}
</Dialog>
