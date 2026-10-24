<script lang="ts">
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { changePlan, listPlans, previewChangePlan, subscribe } from '#lib/api/generated/index.js';
	import { reachGoal, MetrikaGoal } from '#lib/utils/metrika.js';
	import { untrack } from 'svelte';
	import type {
		BillingPlanResponse,
		PaymentProviderEnum,
		ScheduledPlanChangeResponse
	} from '#lib/api/generated/index.js';
	import { toast } from 'svelte-sonner';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Dialog } from '#lib/components/ui/dialog/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { formatCostMinor, formatDateShort, getErrorMessage, minorToMajor } from '#lib/utils/index.js';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { PlanChangeDirection, SubscriptionStatus } from '#lib/constants.js';
	import { planPriceLabel, planTermsLabel } from './helpers';
	import { pricingTierMessages } from '#lib/i18n/lookups-website.js';
	import type { PricingTierKey } from '#lib/data/pricing.js';
	import TierCard from '#lib/components/website/TierCard.svelte';

	interface Props {
		open: boolean;
		currentPlan: BillingPlanResponse | null;
		scheduledChange: ScheduledPlanChangeResponse | null;
		subscriptionStatus: string | null;
		cancelAtPeriodEnd: boolean;
		canChangePlan: boolean;
		cardProvider: PaymentProviderEnum;
		onChanged: () => Promise<void> | void;
	}

	let {
		open = $bindable(),
		currentPlan,
		scheduledChange,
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
	let submittingPlanId = $state<string | null>(null);
	let pendingPlan = $state<BillingPlanResponse | null>(null);
	const previewBody = $derived(pendingPlan && !needsCheckout ? { new_plan_id: pendingPlan.id } : null);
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

	function isCurrent(plan: BillingPlanResponse): boolean {
		if (needsCheckout) return false;
		return plan.id === currentPlan?.id;
	}

	function isScheduledPlan(plan: BillingPlanResponse): boolean {
		if (!scheduledChange) return false;
		return plan.id === scheduledChange.plan.id;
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

	const isScheduled = $derived(preview?.direction === PlanChangeDirection.DOWNGRADE);
	const appliesAt = $derived(preview?.applies_at ? formatDateShort(preview.applies_at, true) : '');
	let previewAmount = $derived(preview ? formatCostMinor(preview.net_charge, preview.currency, 2) : '');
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
				const changed = await changePlan({
					body: { new_plan_id: pendingPlan.id },
					throwOnError: true
				});
				toast.success(
					changed.scheduled_change
						? m.settings_changeplan_scheduled_success({
								date: formatDateShort(changed.scheduled_change.applies_at, true)
							})
						: m.settings_changeplan_success()
				);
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

	{#if currentPlan && currentPlan.monthly_price > 0 && !currentPlan.is_active}
		<p class="text-muted-foreground mb-4 text-sm" data-testid="archived-plan-notice">
			{m.settings_changeplan_archived_notice()}
		</p>
	{/if}

	{#if pendingPlan}
		<div class="space-y-4">
			<div class="bg-muted/30 divide-border/40 divide-y rounded-xl">
				{#if currentPlan && !needsCheckout}
					<div class="flex items-center justify-between gap-3 p-3">
						<span class="text-muted-foreground text-xs tracking-wide uppercase">
							{m.settings_changeplan_current_label()}
						</span>
						<div class="text-muted-foreground text-right text-sm">
							<p>{tierDisplayName(currentPlan)} — {planPriceLabel(currentPlan)}</p>
							<p class="mt-1 text-xs">{planTermsLabel(currentPlan)}</p>
						</div>
					</div>
				{/if}
				<div class="flex items-center justify-between gap-3 p-3">
					<span class="text-primary text-xs font-semibold tracking-wide uppercase">
						{m.settings_changeplan_new_label()}
					</span>
					<div class="text-right">
						<p class="text-foreground text-sm font-semibold">
							{tierDisplayName(pendingPlan)} — {planPriceLabel(pendingPlan)}
						</p>
						<p class="text-muted-foreground mt-1 text-xs">{planTermsLabel(pendingPlan)}</p>
					</div>
				</div>
			</div>
			{#if preview && !isScheduled}
				<dl class="space-y-2 text-sm" data-testid="plan-change-quote">
					<div class="flex justify-between gap-3">
						<dt class="text-muted-foreground">{m.settings_changeplan_quote_service()}</dt>
						<dd class="text-right tabular-nums">{formatCostMinor(preview.new_prorated_cost, preview.currency, 2)}</dd>
					</div>
					<div class="flex justify-between gap-3">
						<dt class="text-muted-foreground">{m.settings_changeplan_quote_credit()}</dt>
						<dd class="text-right tabular-nums">
							{formatCostMinor(preview.credit_for_remaining, preview.currency, 2)}
						</dd>
					</div>
					<div class="border-border/60 flex justify-between gap-3 border-t pt-2 font-medium">
						<dt>{m.settings_changeplan_quote_due()}</dt>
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
			{:else if isScheduled}
				<p class="text-muted-foreground text-sm" data-testid="plan-change-scheduled">
					{m.settings_changeplan_preview_scheduled({ date: appliesAt })}
				</p>
			{:else if preview === null}
				<p class="text-error-700 text-sm">{m.settings_changeplan_preview_failed()}</p>
			{/if}
		</div>
	{:else}
		<div class="space-y-4">
			{#if isLoading}
				<div class="flex items-center justify-center py-12">
					<Spinner size="lg" />
				</div>
			{:else}
				<div class="mx-auto grid max-w-5xl grid-cols-[repeat(auto-fit,minmax(min(100%,19rem),1fr))] gap-6">
					{#each plans as plan (plan.id)}
						{@const current = isCurrent(plan)}
						{@const scheduled = isScheduledPlan(plan)}
						<TierCard
							tierKey={plan.tier as PricingTierKey}
							price={minorToMajor(plan.monthly_price)}
							currency={plan.currency}
							includedMinutes={plan.included_minutes}
							overageRatePerMinute={minorToMajor(plan.price_per_extra_minute)}
							highlighted={current}
						>
							{#snippet badge()}
								{#if current}
									<Badge variant="secondary">{m.settings_changeplan_current()}</Badge>
								{:else if scheduled}
									<Badge variant="secondary">{m.settings_changeplan_scheduled_plan()}</Badge>
								{/if}
							{/snippet}
							{#snippet action()}
								<Button
									class="w-full"
									variant={current || scheduled ? 'outline' : 'default'}
									disabled={current || scheduled || submittingPlanId !== null}
									onclick={() => (pendingPlan = plan)}
								>
									{#if current}
										{m.settings_changeplan_current()}
									{:else if scheduled}
										{m.settings_changeplan_scheduled_plan()}
									{:else}
										{m.settings_changeplan_select()}
									{/if}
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
			<Button
				onclick={handleConfirm}
				disabled={submittingPlanId !== null ||
					(!needsCheckout && (previewLoading || preview === null || preview.requires_topup))}
			>
				{#if submittingPlanId}<Spinner size="sm" class="mr-2" />{/if}
				{needsCheckout && pendingPlan
					? m.settings_changeplan_pay({
							amount: formatCostMinor(pendingPlan.monthly_price, pendingPlan.currency, 2)
						})
					: m.common_confirm()}
			</Button>
			<Button variant="outline" onclick={() => (pendingPlan = null)} disabled={submittingPlanId !== null}>
				{m.common_cancel()}
			</Button>
		{/if}
	{/snippet}
</Dialog>
