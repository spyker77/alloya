<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import {
		cancelScheduledPlanChange,
		cancelSubscription,
		getBillingOverview,
		resumeSubscription
	} from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Card, CardContent } from '$lib/components/ui/card';
	import { Dialog } from '$lib/components/ui/dialog';
	import { Spinner } from '$lib/components/ui/spinner';
	import { LoadError } from '$lib/components/ui/load-error';
	import { deriveRunway, formatDateShort, getErrorMessage } from '$lib/utils';
	import { createResource } from '$lib/utils/resource.svelte';
	import { REGION } from '$lib/region';
	import BalanceCard from './billing/BalanceCard.svelte';
	import BillingStatusBanner from './billing/BillingStatusBanner.svelte';
	import { paysByWire } from './billing/helpers';
	import ChangePlanDialog from './billing/ChangePlanDialog.svelte';
	import CurrentPlanCard from './billing/CurrentPlanCard.svelte';
	import LegalEntityProfileCard from './billing/LegalEntityProfileCard.svelte';
	import PaymentHistoryCard from './billing/PaymentHistoryCard.svelte';
	import TopupDialog from './billing/TopupDialog.svelte';

	const billing = createResource(() => getBillingOverview({ throwOnError: true }), {
		immediate: true,
		onError: () => m.errors_loadingdata()
	});

	let showTopupDialog = $state(false);
	let showCancelDialog = $state(false);
	let showChangePlanDialog = $state(false);

	function handlePlanAction(): void {
		if (!billing.data) return;
		if (!billing.data.can_change_plan) {
			handleResubscribe();
			return;
		}
		showChangePlanDialog = true;
	}

	function handleResubscribe(): void {
		if (paysByWire(subscription?.payment_provider)) {
			document.querySelector('[data-testid="legal-entity-profile-card"]')?.scrollIntoView({ behavior: 'smooth' });
			return;
		}
		showChangePlanDialog = true;
	}

	let subscription = $derived(billing.data?.subscription ?? null);
	let plan = $derived(subscription?.plan ?? null);
	let currency = $derived(plan?.currency ?? REGION.DEFAULT_CURRENCY);
	let recentPayments = $derived(billing.data?.recent_payments ?? []);
	let trialSummary = $derived(billing.data?.trial ?? null);

	let runway = $derived(
		deriveRunway({
			trial: trialSummary,
			subscription,
			cycleSecondsUsed: billing.data?.cycle_seconds_used ?? 0,
			includedSecondsRemaining: billing.data?.included_seconds_remaining ?? 0,
			monthlyBurnMinor: billing.data?.monthly_burn_minor ?? 0
		})
	);

	const cancel = createResource(
		async () => {
			await cancelSubscription({ throwOnError: true });
			showCancelDialog = false;
			toast.success(m.settings_cancelsubscription_success());
			await billing.refresh();
		},
		{
			onError: (err) => {
				const message = getErrorMessage(err, m.errors_generic());
				toast.error(message);
				return message;
			}
		}
	);

	const resume = createResource(
		async () => {
			await resumeSubscription({ throwOnError: true });
			toast.success(m.settings_resumesubscription_success());
			await billing.refresh();
		},
		{
			onError: (err) => {
				const message = getErrorMessage(err, m.errors_generic());
				toast.error(message);
				return message;
			}
		}
	);

	const cancelScheduled = createResource(
		async () => {
			await cancelScheduledPlanChange({ throwOnError: true });
			toast.success(m.settings_changeplan_scheduled_cancel_success());
			await billing.refresh();
		},
		{
			onError: (err) => {
				const message = getErrorMessage(err, m.errors_generic());
				toast.error(message);
				return message;
			}
		}
	);

	function openCancelDialog() {
		showCancelDialog = true;
	}
</script>

<div class="space-y-6">
	{#if billing.error && !billing.data}
		<Card>
			<CardContent>
				<LoadError onRetry={() => billing.run()} />
			</CardContent>
		</Card>
	{:else if !billing.data}
		<Card>
			<CardContent class="flex items-center justify-center py-12">
				<Spinner size="lg" />
			</CardContent>
		</Card>
	{:else}
		<BillingStatusBanner
			overview={billing.data}
			{runway}
			onTopupClick={() => (showTopupDialog = true)}
			onResubscribeClick={handleResubscribe}
		/>

		<CurrentPlanCard
			{subscription}
			{plan}
			{trialSummary}
			{runway}
			renewalPriceMinor={billing.data?.renewal_price_minor ?? 0}
			renewalCreditMinor={billing.data?.renewal_credit_minor ?? 0}
			autopayEnabled={billing.data?.autopay_enabled ?? false}
			wireInvoiceTermDays={billing.data.wire_invoice_term_days}
			canChangePlan={billing.data.can_change_plan}
			canSubscribe={billing.data.can_subscribe}
			canCancel={billing.data.can_cancel}
			canResume={billing.data.can_resume}
			scheduledChange={billing.data.scheduled_change}
			usageCycleEnd={billing.data.usage_cycle_end}
			isLoading={billing.isLoading}
			isResuming={resume.isLoading}
			isCancellingScheduled={cancelScheduled.isLoading}
			onCancelClick={openCancelDialog}
			onResumeClick={() => resume.run()}
			onCancelScheduledClick={() => cancelScheduled.run()}
			onChangePlanClick={handlePlanAction}
		/>

		<BalanceCard
			{subscription}
			rentalAtRisk={runway?.rentalAtRisk ?? false}
			onReload={billing.refresh}
			onTopupClick={() => (showTopupDialog = true)}
		/>

		<LegalEntityProfileCard canSubscribe={billing.data.can_subscribe} onBillingChanged={billing.refresh} />

		<PaymentHistoryCard {recentPayments} isLoading={billing.isLoading} />
	{/if}
</div>

{#if billing.data}
	<TopupDialog
		bind:open={showTopupDialog}
		{currency}
		cardProvider={billing.data.card_provider}
		onReload={billing.refresh}
	/>

	<ChangePlanDialog
		bind:open={showChangePlanDialog}
		currentPlan={plan}
		scheduledChange={billing.data.scheduled_change}
		subscriptionStatus={subscription?.status ?? null}
		cancelAtPeriodEnd={subscription?.cancel_at_period_end ?? false}
		canChangePlan={billing.data.can_change_plan}
		cardProvider={billing.data.card_provider}
		onChanged={billing.refresh}
	/>

	<Dialog bind:open={showCancelDialog} title={m.settings_cancelsubscription()}>
		<div class="space-y-4">
			<p class="text-muted-foreground text-sm">{m.settings_confirmcancelsubscription()}</p>
			<p class="text-muted-foreground text-sm">
				{#if subscription?.current_period_end && new Date(subscription.current_period_end) > new Date()}
					{m.settings_cancel_option_period_end_desc({
						date: formatDateShort(subscription.current_period_end, true)
					})}
				{:else}
					{m.settings_cancel_option_period_end_desc_nodate()}
				{/if}
			</p>
			{#if (billing.data?.monthly_burn_minor ?? 0) > 0}
				<p class="text-warning-700 text-sm">{m.settings_cancel_releases_numbers()}</p>
			{/if}
		</div>
		{#snippet footer()}
			<Button variant="outline" onclick={() => (showCancelDialog = false)} disabled={cancel.isLoading}>
				{m.common_cancel()}
			</Button>
			<Button variant="destructive" onclick={() => cancel.run()} disabled={cancel.isLoading}>
				{#if cancel.isLoading}<Spinner size="sm" class="mr-2" />{/if}
				{m.settings_cancel_confirm_action()}
			</Button>
		{/snippet}
	</Dialog>
{/if}
