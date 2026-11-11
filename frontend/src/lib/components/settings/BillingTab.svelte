<script lang="ts">
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import {
		cancelScheduledPlanChange,
		cancelSubscription,
		checkPaymentStatus,
		getBillingOverview,
		resumeSubscription
	} from '#lib/api/generated/index.js';
	import { toast } from 'svelte-sonner';
	import { onMount } from 'svelte';
	import { liveWebSocket } from '#lib/stores/websocket.svelte.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Card, CardContent } from '#lib/components/ui/card/index.js';
	import { Dialog } from '#lib/components/ui/dialog/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { LoadError } from '#lib/components/ui/load-error/index.js';
	import { deriveRunway, formatDateShort, getErrorMessage } from '#lib/utils/index.js';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { REGION } from '#lib/region.js';
	import BalanceCard from './billing/BalanceCard.svelte';
	import BillingStatusBanner from './billing/BillingStatusBanner.svelte';
	import { paysByWire } from './billing/helpers';
	import ChangePlanDialog from './billing/ChangePlanDialog.svelte';
	import CurrentPlanCard from './billing/CurrentPlanCard.svelte';
	import LegalEntityProfileCard from './billing/LegalEntityProfileCard.svelte';
	import PaymentHistoryCard from './billing/PaymentHistoryCard.svelte';
	import TopupDialog from './billing/TopupDialog.svelte';

	const BILLING_REFRESH_MS = 30_000;
	const billing = createResource((signal) => getBillingOverview({ signal, throwOnError: true }), {
		onError: () => m.errors_loadingdata()
	});
	let refreshTask = $state<Promise<void> | null>(null);
	let disposed = false;

	let showTopupDialog = $state(false);
	let showCancelDialog = $state(false);
	let showChangePlanDialog = $state(false);
	let checkingPaymentId = $state<string | null>(null);
	let checkedPaymentId = $state<string | null>(null);

	function refreshBilling(): Promise<void> {
		if (disposed) return Promise.resolve();
		if (refreshTask) return refreshTask;
		refreshTask = billing
			.run({ silent: billing.data !== null || Boolean(billing.error) })
			.then((result) => {
				if (!disposed) billing.setError(result ? '' : m.errors_loadingdata());
			})
			.finally(() => {
				refreshTask = null;
			});
		return refreshTask;
	}

	async function reloadBilling(): Promise<void> {
		await refreshTask;
		await refreshBilling();
	}

	onMount(() => {
		const refreshVisible = () => {
			if (document.visibilityState !== 'hidden' && !checkingPaymentId) void refreshBilling();
		};
		refreshVisible();
		const timer = setInterval(refreshVisible, BILLING_REFRESH_MS);
		const unsubscribe = liveWebSocket.on('reconnected', refreshVisible);
		window.addEventListener('focus', refreshVisible);
		window.addEventListener('pageshow', refreshVisible);
		window.addEventListener('online', refreshVisible);
		document.addEventListener('visibilitychange', refreshVisible);
		return () => {
			disposed = true;
			clearInterval(timer);
			unsubscribe();
			window.removeEventListener('focus', refreshVisible);
			window.removeEventListener('pageshow', refreshVisible);
			window.removeEventListener('online', refreshVisible);
			document.removeEventListener('visibilitychange', refreshVisible);
			billing.reset();
		};
	});

	async function handleCheckPayment(paymentId: string) {
		if (checkingPaymentId || billing.error) return;
		checkingPaymentId = paymentId;
		checkedPaymentId = null;
		try {
			await checkPaymentStatus({ path: { payment_id: paymentId }, throwOnError: true });
			await reloadBilling();
			if (!disposed && !billing.error) checkedPaymentId = paymentId;
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			checkingPaymentId = null;
		}
	}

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
	let recentPayments = $derived.by(() => {
		const recent = billing.data?.recent_payments ?? [];
		const blocking = billing.data?.blocking_payment;
		return blocking ? [blocking, ...recent.filter((payment) => payment.id !== blocking.id)] : recent;
	});
	let trialSummary = $derived(billing.data?.trial ?? null);

	$effect(() => {
		if (!billing.data?.can_topup) showTopupDialog = false;
	});

	let runway = $derived(
		deriveRunway({
			trial: trialSummary,
			subscription,
			cycleSecondsUsed: billing.data?.cycle_seconds_used ?? 0,
			includedSecondsRemaining: billing.data?.included_seconds_remaining ?? 0,
			includedSecondsTotal: billing.data?.included_seconds_total ?? 0,
			monthlyBurnMinor: billing.data?.monthly_burn_minor ?? 0
		})
	);

	const cancel = createResource(
		async () => {
			await cancelSubscription({ throwOnError: true });
			showCancelDialog = false;
			toast.success(m.settings_cancelsubscription_success());
			await reloadBilling();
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
			await reloadBilling();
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
			await reloadBilling();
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
	{#if billing.error}
		<Card>
			<CardContent>
				<LoadError onRetry={refreshBilling} retrying={refreshTask !== null} />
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
			canCancelScheduledChange={billing.data.can_cancel_scheduled_change}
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
			canTopup={billing.data.can_topup}
			rentalAtRisk={runway?.rentalAtRisk ?? false}
			onReload={reloadBilling}
			onTopupClick={() => (showTopupDialog = true)}
		/>

		<LegalEntityProfileCard canSubscribe={billing.data.can_subscribe} onBillingChanged={reloadBilling} />

		<PaymentHistoryCard
			{recentPayments}
			blockingPaymentId={billing.data.blocking_payment?.id}
			isLoading={billing.isLoading}
			{checkingPaymentId}
			{checkedPaymentId}
			onCheckStatus={handleCheckPayment}
		/>
	{/if}
</div>

{#if billing.data && !billing.error}
	{#if billing.data.can_topup}
		<TopupDialog
			bind:open={showTopupDialog}
			{currency}
			cardProvider={billing.data.card_provider}
			onReload={reloadBilling}
		/>
	{/if}

	<ChangePlanDialog
		bind:open={showChangePlanDialog}
		currentPlan={plan}
		scheduledChange={billing.data.scheduled_change}
		subscriptionStatus={subscription?.status ?? null}
		cancelAtPeriodEnd={subscription?.cancel_at_period_end ?? false}
		canChangePlan={billing.data.can_change_plan}
		cardProvider={billing.data.card_provider}
		onChanged={reloadBilling}
	/>

	<Dialog bind:open={showCancelDialog} title={m.settings_cancelsubscription()}>
		<div class="space-y-4">
			<p class="text-muted-foreground text-sm">{m.settings_confirmcancelsubscription()}</p>
			<p class="text-muted-foreground text-sm">
				{#if billing.data?.cancel_is_immediate}
					{m.settings_cancel_immediate_desc()}
				{:else if subscription?.current_period_end}
					{m.settings_cancel_option_period_end_desc({
						date: formatDateShort(subscription.current_period_end, true)
					})}
				{/if}
			</p>
			{#if (billing.data?.numbers_released_by_cancel ?? 0) > 0}
				<p class="text-warning-700 text-sm">{m.settings_cancel_releases_numbers()}</p>
			{/if}
		</div>
		{#snippet footer()}
			<Button variant="destructive" onclick={() => cancel.run()} disabled={cancel.isLoading}>
				{#if cancel.isLoading}<Spinner size="sm" class="mr-2" />{/if}
				{m.settings_cancel_confirm_action()}
			</Button>
			<Button variant="outline" onclick={() => (showCancelDialog = false)} disabled={cancel.isLoading}>
				{m.common_cancel()}
			</Button>
		{/snippet}
	</Dialog>
{/if}
