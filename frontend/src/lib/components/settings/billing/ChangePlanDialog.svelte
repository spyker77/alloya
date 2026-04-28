<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { changePlan, listPlans, subscribe } from '$lib/api/generated';
	import type { BillingPlanResponse, BillingIntervalEnum } from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { Badge } from '$lib/components/ui/badge';
	import { Button } from '$lib/components/ui/button';
	import { Dialog } from '$lib/components/ui/dialog';
	import { SegmentedControl } from '$lib/components/ui/segmented-control';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Check } from 'lucide-svelte';
	import { cn, formatCost, formatNumber, getErrorMessage, minorToMajor } from '$lib/utils';
	import { pricingTierMessages } from '$lib/i18n/lookups';
	import type { PricingTierKey } from '$lib/data/pricing';

	interface Props {
		open: boolean;
		currentPlanId: string | null;
		currentBillingInterval: BillingIntervalEnum | null;
		currentMonthlyPrice: number | null;
		/** True when the workspace is on a trial. Flips the confirm action from
		 *  in-place proration (``change_plan``) to a provider-hosted checkout
		 *  (``subscribe``) and tweaks the receipt layout + narrative. */
		isTrial?: boolean;
		onChanged: () => Promise<void> | void;
	}

	let {
		open = $bindable(),
		currentPlanId,
		currentBillingInterval,
		currentMonthlyPrice,
		isTrial = false,
		onChanged
	}: Props = $props();

	let plans = $state<BillingPlanResponse[]>([]);
	let isLoading = $state(false);
	let billingInterval = $state<BillingIntervalEnum>('monthly');
	let submittingPlanId = $state<string | null>(null);
	let pendingPlan = $state<BillingPlanResponse | null>(null);

	// Seed the interval from the current subscription when the dialog opens,
	// so annual subscribers don't accidentally switch to monthly on confirm.
	$effect(() => {
		if (open) {
			billingInterval = currentBillingInterval ?? 'monthly';
			if (plans.length === 0 && !isLoading) void load();
		}
	});

	async function load() {
		isLoading = true;
		try {
			plans = await listPlans({ throwOnError: true });
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			isLoading = false;
		}
	}

	// Mirror the marketing pricing page: prices are always shown as ``/мес``
	// (per month). When annual is selected, divide yearly_price by 12 so the
	// customer thinks in monthly budget. Discount framing lives in a single
	// note below the cards ("При оплате за год — 2 месяца бесплатно") rather
	// than as a per-tile percent — same brand voice across pricing + dashboard.
	function priceForInterval(plan: BillingPlanResponse): number {
		return billingInterval === 'yearly' ? plan.yearly_price / 12 : plan.monthly_price;
	}

	function isCurrent(plan: BillingPlanResponse): boolean {
		return plan.id === currentPlanId && billingInterval === currentBillingInterval;
	}

	function formatPriceWithInterval(plan: BillingPlanResponse): string {
		const priceLabel = formatCost(minorToMajor(priceForInterval(plan)), plan.currency, 0);
		// Always /мес — yearly prices are pre-divided by 12 in priceForInterval.
		return `${priceLabel}${m.settings_permonth()}`;
	}

	function tierDisplayName(plan: BillingPlanResponse): string {
		const msgs = pricingTierMessages(plan.tier as PricingTierKey);
		return msgs?.name() ?? plan.name;
	}

	let currentPlan = $derived(plans.find((p) => p.id === currentPlanId) ?? null);

	// Compare monthly-equivalent prices so swapping interval+tier both narrate
	// correctly. Null when we can't tell (e.g. no current plan loaded yet).
	let pendingDirection = $derived.by<'upgrade' | 'downgrade' | 'same' | null>(() => {
		if (!pendingPlan || currentMonthlyPrice === null) return null;
		const newMonthly = billingInterval === 'yearly' ? pendingPlan.yearly_price / 12 : pendingPlan.monthly_price;
		if (newMonthly > currentMonthlyPrice) return 'upgrade';
		if (newMonthly < currentMonthlyPrice) return 'downgrade';
		return 'same';
	});

	let dialogTitle = $derived(pendingPlan ? m.settings_changeplan_confirm_title() : m.settings_changeplan_title());

	async function handleConfirm() {
		if (!pendingPlan) return;
		submittingPlanId = pendingPlan.id;
		try {
			if (isTrial) {
				// Trial → active: the backend creates a pending payment and hands
				// us a provider-hosted checkout URL to redirect to. On success the
				// user returns via ``success_url`` and the subscription flips to
				// ACTIVE via webhook.
				const origin = window.location.origin;
				const resp = await subscribe({
					body: {
						plan_id: pendingPlan.id,
						payment_provider: 'cloudpayments',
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
				// No redirect came back (shouldn't happen with CloudPayments but keep a safety net).
				toast.success(m.settings_changeplan_success());
			} else {
				await changePlan({
					body: { new_plan_id: pendingPlan.id, billing_interval: billingInterval },
					throwOnError: true
				});
				toast.success(m.settings_changeplan_success());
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
	class={pendingPlan ? 'max-w-md' : 'max-w-3xl'}
	onOpenChange={(o) => {
		if (!o) pendingPlan = null;
	}}
>
	{#snippet description()}
		{#if pendingPlan}
			{m.settings_changeplan_confirm_description()}
		{:else}
			{m.settings_changeplan_description()}
		{/if}
	{/snippet}

	{#if pendingPlan}
		<!-- Confirmation step: mini receipt (current → new) + direction narrative.
		     Trial users skip the "current" row entirely — there's nothing to
		     strike through — and get the checkout-redirect narrative. -->
		<div class="space-y-4">
			<div class="border-border/50 bg-muted/30 divide-border/40 divide-y rounded-xl border">
				{#if currentPlan && !isTrial}
					<div class="flex items-center justify-between gap-3 p-3">
						<span class="text-muted-foreground text-xs tracking-wide uppercase">
							{m.settings_changeplan_current_label()}
						</span>
						<span class="text-muted-foreground text-sm line-through">
							{tierDisplayName(currentPlan)} — {formatPriceWithInterval(currentPlan)}
						</span>
					</div>
				{/if}
				<div class="flex items-center justify-between gap-3 p-3">
					<span class="text-primary text-xs font-semibold tracking-wide uppercase">
						{m.settings_changeplan_new_label()}
					</span>
					<span class="text-foreground text-sm font-semibold">
						{tierDisplayName(pendingPlan)} — {formatPriceWithInterval(pendingPlan)}
					</span>
				</div>
			</div>
			{#if isTrial}
				<p class="text-muted-foreground text-sm">{m.settings_changeplan_narrative_trial()}</p>
			{:else if pendingDirection === 'upgrade'}
				<p class="text-muted-foreground text-sm">{m.settings_changeplan_narrative_upgrade()}</p>
			{:else if pendingDirection === 'downgrade'}
				<p class="text-muted-foreground text-sm">{m.settings_changeplan_narrative_downgrade()}</p>
			{/if}
		</div>
	{:else}
		<div class="space-y-4">
			<div class="flex justify-center">
				<SegmentedControl
					segments={[
						{ id: 'monthly', label: m.website_pricing_toggle_monthly() },
						{ id: 'yearly', label: m.website_pricing_toggle_annual() }
					]}
					value={billingInterval}
					onchange={(id) => (billingInterval = id as BillingIntervalEnum)}
				/>
			</div>

			{#if isLoading}
				<div class="flex items-center justify-center py-12">
					<Spinner size="lg" />
				</div>
			{:else}
				<div class="grid gap-3 md:grid-cols-3">
					{#each plans as plan (plan.id)}
						{@const tierMsgs = pricingTierMessages(plan.tier as PricingTierKey)}
						{@const tierName = tierMsgs?.name() ?? plan.name}
						{@const current = isCurrent(plan)}
						<div
							class={cn(
								'flex flex-col rounded-xl border p-4',
								current ? 'border-primary/40 bg-primary/5' : 'border-border/50 bg-muted/30'
							)}
						>
							<div class="flex items-center justify-between gap-2">
								<h3 class="font-semibold">{tierName}</h3>
								{#if current}
									<Badge variant="secondary">{m.settings_changeplan_current()}</Badge>
								{/if}
							</div>
							<p class="mt-2 flex flex-wrap items-baseline gap-x-1 text-2xl font-bold">
								<span>{formatCost(minorToMajor(priceForInterval(plan)), plan.currency, 0)}</span>
								<span class="text-muted-foreground text-sm font-normal">
									{m.settings_permonth()}
								</span>
							</p>
							<ul class="text-muted-foreground mt-3 mb-4 space-y-1.5 text-xs">
								<li class="flex items-start gap-1.5">
									<Check class="text-success mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
									<span>
										<strong class="text-foreground">{formatNumber(plan.included_minutes)}</strong>
										{m.website_pricing_tier_included()}
									</span>
								</li>
								<li class="flex items-start gap-1.5">
									<Check class="text-success mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
									<span>
										<strong class="text-foreground"
											>{formatCost(minorToMajor(plan.price_per_extra_minute), plan.currency)}</strong
										>
										{m.website_pricing_tier_overage()}
									</span>
								</li>
								<li class="flex items-start gap-1.5">
									<Check class="text-success mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
									<span>{m.website_pricing_tier_feature_all()}</span>
								</li>
							</ul>
							<Button
								class="mt-auto w-full"
								variant={current ? 'outline' : 'default'}
								disabled={current || submittingPlanId !== null}
								onclick={() => (pendingPlan = plan)}
							>
								{current ? m.settings_changeplan_current() : m.settings_changeplan_select()}
							</Button>
						</div>
					{/each}
				</div>
				{#if billingInterval === 'yearly'}
					<p class="text-muted-foreground mt-2 text-center text-sm">
						{m.website_pricing_tier_annual_note()}
					</p>
				{/if}
			{/if}
		</div>
	{/if}

	{#snippet footer()}
		{#if pendingPlan}
			<div class="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end sm:gap-3">
				<Button variant="outline" onclick={() => (pendingPlan = null)} disabled={submittingPlanId !== null}>
					{m.common_cancel()}
				</Button>
				<Button onclick={handleConfirm} disabled={submittingPlanId !== null}>
					{#if submittingPlanId}<Spinner size="sm" class="mr-2" />{/if}
					{m.common_confirm()}
				</Button>
			</div>
		{/if}
	{/snippet}
</Dialog>
