<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { cancelSubscription, getBillingOverview } from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Dialog } from '$lib/components/ui/dialog';
	import { SegmentedControl } from '$lib/components/ui/segmented-control';
	import { Spinner } from '$lib/components/ui/spinner';
	import { SubscriptionStatus } from '$lib/constants';
	import { formatDateShort, getErrorMessage } from '$lib/utils';
	import { createResource } from '$lib/utils/resource.svelte';
	import BalanceCard from './billing/BalanceCard.svelte';
	import BillingStatusBanner from './billing/BillingStatusBanner.svelte';
	import ChangePlanDialog from './billing/ChangePlanDialog.svelte';
	import CurrentPlanCard from './billing/CurrentPlanCard.svelte';
	import LegalEntityProfileCard from './billing/LegalEntityProfileCard.svelte';
	import PaymentHistoryCard from './billing/PaymentHistoryCard.svelte';
	import PaymentMethodsCard from './billing/PaymentMethodsCard.svelte';
	import TopupDialog from './billing/TopupDialog.svelte';

	const billing = createResource(() => getBillingOverview({ throwOnError: true }), {
		immediate: true,
		onError: () => m.errors_loadingdata()
	});

	let showTopupDialog = $state(false);
	let showCancelDialog = $state(false);
	let cancelMode = $state<'period_end' | 'immediate'>('period_end');
	let showChangePlanDialog = $state(false);

	let subscription = $derived(billing.data?.subscription ?? null);
	let plan = $derived(subscription?.plan ?? null);
	let paymentMethods = $derived(billing.data?.payment_methods ?? []);
	let recentPayments = $derived(billing.data?.recent_payments ?? []);
	let trialSummary = $derived(billing.data?.trial ?? null);
	let hasPaymentMethod = $derived(paymentMethods.length > 0);

	const cancel = createResource(
		async () => {
			await cancelSubscription({ body: { immediate: cancelMode === 'immediate' }, throwOnError: true });
			showCancelDialog = false;
			toast.success(m.settings_cancelsubscription());
			await billing.refresh();
		},
		{ onError: (err) => getErrorMessage(err, m.errors_generic()) }
	);

	$effect(() => {
		if (cancel.error) toast.error(cancel.error);
	});

	function openCancelDialog() {
		cancelMode = 'period_end';
		showCancelDialog = true;
	}
</script>

<div class="space-y-6">
	<BillingStatusBanner overview={billing.data} onTopupClick={() => (showTopupDialog = true)} />

	<CurrentPlanCard
		{subscription}
		{plan}
		{trialSummary}
		isLoading={billing.isLoading}
		onCancelClick={openCancelDialog}
		onChangePlanClick={() => (showChangePlanDialog = true)}
	/>

	<BalanceCard
		{subscription}
		{hasPaymentMethod}
		onReload={billing.refresh}
		onTopupClick={() => (showTopupDialog = true)}
	/>

	<PaymentMethodsCard
		{paymentMethods}
		isLoading={billing.isLoading}
		onDeleted={billing.refresh}
		onAddClick={() => (showTopupDialog = true)}
	/>

	<PaymentHistoryCard {recentPayments} isLoading={billing.isLoading} />

	<LegalEntityProfileCard />
</div>

<TopupDialog bind:open={showTopupDialog} onReload={billing.refresh} />

<ChangePlanDialog
	bind:open={showChangePlanDialog}
	currentPlanId={plan?.id ?? null}
	currentBillingInterval={subscription?.billing_interval ?? null}
	currentMonthlyPrice={plan?.monthly_price ?? null}
	isTrial={subscription?.status === SubscriptionStatus.TRIALING}
	onChanged={billing.refresh}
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
				disabled={cancel.isLoading}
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
			<Button variant="outline" onclick={() => (showCancelDialog = false)} disabled={cancel.isLoading}>
				{m.common_cancel()}
			</Button>
			<Button variant="destructive" onclick={() => cancel.run()} disabled={cancel.isLoading}>
				{#if cancel.isLoading}<Spinner size="sm" class="mr-2" />{/if}
				{m.settings_cancel_confirm_action()}
			</Button>
		</div>
	{/snippet}
</Dialog>
