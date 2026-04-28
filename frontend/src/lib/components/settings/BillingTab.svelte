<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { cancelSubscription, getBillingOverview } from '$lib/api/generated';
	import type { BillingOverviewResponse as BillingOverview } from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Dialog } from '$lib/components/ui/dialog';
	import { SegmentedControl } from '$lib/components/ui/segmented-control';
	import { Spinner } from '$lib/components/ui/spinner';
	import { SubscriptionStatus } from '$lib/constants';
	import { formatDateShort, getErrorMessage } from '$lib/utils';
	import BalanceCard from './billing/BalanceCard.svelte';
	import BillingStatusBanner from './billing/BillingStatusBanner.svelte';
	import ChangePlanDialog from './billing/ChangePlanDialog.svelte';
	import CurrentPlanCard from './billing/CurrentPlanCard.svelte';
	import LegalEntityProfileCard from './billing/LegalEntityProfileCard.svelte';
	import PaymentHistoryCard from './billing/PaymentHistoryCard.svelte';
	import PaymentMethodsCard from './billing/PaymentMethodsCard.svelte';
	import TopupDialog from './billing/TopupDialog.svelte';

	let billingOverview = $state<BillingOverview | null>(null);
	let isLoadingBilling = $state(false);
	let hasLoadedBilling = $state(false);

	// Lifted here so both BalanceCard and the status banner trigger the same instance.
	let showTopupDialog = $state(false);

	let showCancelDialog = $state(false);
	let isCancelling = $state(false);
	let cancelMode = $state<'period_end' | 'immediate'>('period_end');

	let showChangePlanDialog = $state(false);

	let subscription = $derived(billingOverview?.subscription ?? null);
	let plan = $derived(subscription?.plan ?? null);
	let paymentMethods = $derived(billingOverview?.payment_methods ?? []);
	let recentPayments = $derived(billingOverview?.recent_payments ?? []);
	let trialSummary = $derived(billingOverview?.trial ?? null);
	let hasPaymentMethod = $derived(paymentMethods.length > 0);

	$effect(() => {
		if (!hasLoadedBilling && !isLoadingBilling) {
			loadBillingOverview();
		}
	});

	async function loadBillingOverview() {
		if (isLoadingBilling) return;
		isLoadingBilling = true;
		try {
			billingOverview = await getBillingOverview({ throwOnError: true });
		} catch (err) {
			console.error('Failed to load billing overview:', err);
			toast.error(m.errors_loadingdata());
		} finally {
			isLoadingBilling = false;
			hasLoadedBilling = true;
		}
	}

	async function handleCancelSubscription() {
		isCancelling = true;
		try {
			await cancelSubscription({ body: { immediate: cancelMode === 'immediate' }, throwOnError: true });
			showCancelDialog = false;
			hasLoadedBilling = false; // trigger reload
			toast.success(m.settings_cancelsubscription());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			isCancelling = false;
		}
	}

	function openCancelDialog() {
		cancelMode = 'period_end';
		showCancelDialog = true;
	}

	function handleMethodDeleted(methodId: string) {
		if (billingOverview) {
			billingOverview = {
				...billingOverview,
				payment_methods: billingOverview.payment_methods.filter((pm) => pm.id !== methodId)
			};
		}
	}
</script>

<div class="space-y-6">
	<BillingStatusBanner overview={billingOverview} onTopupClick={() => (showTopupDialog = true)} />

	<CurrentPlanCard
		{subscription}
		{plan}
		{trialSummary}
		isLoading={isLoadingBilling}
		onCancelClick={openCancelDialog}
		onChangePlanClick={() => (showChangePlanDialog = true)}
	/>

	<BalanceCard
		{subscription}
		{hasPaymentMethod}
		onReload={loadBillingOverview}
		onTopupClick={() => (showTopupDialog = true)}
	/>

	<PaymentMethodsCard
		{paymentMethods}
		isLoading={isLoadingBilling}
		onDeleted={handleMethodDeleted}
		onAddClick={() => (showTopupDialog = true)}
	/>

	<PaymentHistoryCard {recentPayments} isLoading={isLoadingBilling} />

	<LegalEntityProfileCard />
</div>

<TopupDialog bind:open={showTopupDialog} onReload={loadBillingOverview} />

<ChangePlanDialog
	bind:open={showChangePlanDialog}
	currentPlanId={plan?.id ?? null}
	currentBillingInterval={subscription?.billing_interval ?? null}
	currentMonthlyPrice={plan?.monthly_price ?? null}
	isTrial={subscription?.status === SubscriptionStatus.TRIALING}
	onChanged={loadBillingOverview}
/>

<!-- Cancel Subscription Dialog -->
<Dialog bind:open={showCancelDialog} title={m.settings_cancelsubscription()}>
	<div class="space-y-4">
		<p class="text-muted-foreground text-sm">{m.settings_confirmcancelsubscription()}</p>

		<div class="space-y-2">
			<p class="text-sm font-medium">{m.settings_cancel_when_label()}</p>
			<SegmentedControl
				segments={[
					{ id: 'period_end', label: m.settings_cancel_option_period_end() },
					{ id: 'immediate', label: m.settings_cancel_option_immediate() }
				]}
				value={cancelMode}
				onchange={(id) => (cancelMode = id as 'period_end' | 'immediate')}
				disabled={isCancelling}
			/>
		</div>

		<p class="text-muted-foreground text-sm">
			{#if cancelMode === 'period_end'}
				{#if subscription?.current_period_end}
					{m.settings_cancel_option_period_end_desc({
						date: formatDateShort(subscription.current_period_end, true)
					})}
				{:else}
					{m.settings_cancel_option_period_end_desc_nodate()}
				{/if}
			{:else}
				{m.settings_cancel_option_immediate_desc()}
			{/if}
		</p>
	</div>
	{#snippet footer()}
		<div class="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end sm:gap-3">
			<Button variant="outline" onclick={() => (showCancelDialog = false)} disabled={isCancelling}>
				{m.common_cancel()}
			</Button>
			<Button variant="destructive" onclick={handleCancelSubscription} disabled={isCancelling}>
				{#if isCancelling}<Spinner size="sm" class="mr-2" />{/if}
				{m.settings_cancel_confirm_action()}
			</Button>
		</div>
	{/snippet}
</Dialog>
