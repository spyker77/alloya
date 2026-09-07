<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { balanceRunway, setSpendCap } from '$lib/api/generated';
	import type { BalanceRunwayResponse, SubscriptionWithPlanResponse } from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Input } from '$lib/components/ui/input';
	import { SubscriptionStatus } from '$lib/constants';
	import { Label } from '$lib/components/ui/label';
	import { SwitchRow } from '$lib/components/ui/switch-row';
	import { CreditCard } from '@lucide/svelte';
	import { currencySymbol, formatCostMinor, getErrorMessage, minorToMajor } from '$lib/utils';
	import { createResource } from '$lib/utils/resource.svelte';
	import { unsavedChanges } from '$lib/stores/unsaved-changes.svelte';
	import { REGION } from '$lib/region';
	import { moneyInputMinor } from './helpers';

	function minorToMajorString(minor: number | null | undefined): string {
		return minor !== null && minor !== undefined ? minorToMajor(minor).toString() : '';
	}

	interface Props {
		subscription: SubscriptionWithPlanResponse | null;
		rentalAtRisk: boolean;
		onReload: () => Promise<void> | void;
		onTopupClick: () => void;
	}

	let { subscription, rentalAtRisk, onReload, onTopupClick }: Props = $props();

	let creditBalance = $derived(subscription?.credit_balance ?? 0);
	let canTopup = $derived(
		subscription !== null &&
			subscription !== undefined &&
			subscription.status !== SubscriptionStatus.TRIALING &&
			subscription.status !== SubscriptionStatus.CANCELLED
	);

	const currency = $derived(subscription?.plan?.currency ?? REGION.DEFAULT_CURRENCY);

	let runway = $state<BalanceRunwayResponse | null>(null);
	$effect(() => {
		void subscription?.credit_balance;
		void loadRunway();
	});

	async function loadRunway() {
		if (!subscription) {
			runway = null;
			return;
		}
		try {
			runway = await balanceRunway({ throwOnError: true });
		} catch {
			runway = null;
		}
	}

	let spendCapEnabled = $state(false);

	let spendCapDraftMajor = $state<string | number | null>('');
	let spendCapMinor = $derived(moneyInputMinor(spendCapDraftMajor));

	let persistedSpendCapEnabled = $derived(subscription?.spend_cap !== null && subscription?.spend_cap !== undefined);
	let persistedSpendCapMajor = $derived(minorToMajorString(subscription?.spend_cap));

	$effect(() => {
		spendCapEnabled = persistedSpendCapEnabled;
		spendCapDraftMajor = persistedSpendCapMajor;
	});

	let spendCapDirty = $derived(
		spendCapEnabled !== persistedSpendCapEnabled || (spendCapEnabled && spendCapMinor !== subscription?.spend_cap)
	);

	$effect(() => {
		unsavedChanges.set('billing-balance', spendCapDirty);
		return () => unsavedChanges.set('billing-balance', false);
	});

	const spendCapSave = createResource(
		async () => {
			await setSpendCap({
				body: { spend_cap: spendCapEnabled ? spendCapMinor : null },
				throwOnError: true
			});
			await onReload();
			await loadRunway();
			toast.success(m.common_saved());
		},
		{
			onError: (err) => {
				const message = getErrorMessage(err, m.errors_generic());
				toast.error(message);
				return message;
			}
		}
	);

	function saveSpendCap() {
		if (!subscription) return;
		if (spendCapEnabled && (spendCapMinor === null || spendCapMinor <= 0)) {
			toast.error(m.billing_spend_cap_invalid());
			return;
		}
		void spendCapSave.run();
	}
</script>

<Card data-testid="billing-balance-card">
	<CardHeader class="flex-col items-stretch gap-3 space-y-0 sm:flex-row sm:items-start sm:justify-between">
		<div class="space-y-1.5">
			<CardTitle>{m.billing_balance_title()}</CardTitle>
			<CardDescription>{m.billing_balance_description()}</CardDescription>
		</div>
		{#if canTopup}
			<Button onclick={onTopupClick} data-testid="billing-topup-button">
				<CreditCard class="mr-2 h-4 w-4" />
				{m.billing_balance_topup()}
			</Button>
		{/if}
	</CardHeader>
	<CardContent>
		<div class="space-y-6">
			<div class="space-y-1.5">
				<p class="text-3xl font-bold">
					{formatCostMinor(creditBalance, currency, 2)}
				</p>
			</div>

			{#if runway && runway.monthly_burn_minor > 0}
				<div class="bg-muted/30 rounded-lg p-3 text-sm">
					<div class="flex justify-between gap-3">
						<span class="text-muted-foreground">{m.billing_balance_burn_label()}</span>
						<span class="font-medium">
							{m.billing_balance_burn_value({
								amount: formatCostMinor(runway.monthly_burn_minor, currency, 2)
							})}
						</span>
					</div>
					{#if creditBalance <= 0}
						<div class="text-warning-700 mt-1 text-xs">{m.billing_balance_empty_with_burn()}</div>
					{:else if rentalAtRisk}
						<div class="text-warning-700 mt-1 text-xs">{m.dashboard_runway_rental_at_risk()}</div>
					{:else if runway.days_remaining !== null && runway.days_remaining !== undefined}
						<div class="text-muted-foreground mt-1 text-xs">
							{m.billing_balance_runway_days({ days: runway.days_remaining })}
						</div>
					{/if}
					<p class="text-muted-foreground mt-2 text-xs">{m.billing_balance_runway_scope()}</p>
				</div>
			{/if}

			{#if subscription}
				<div id="billing-spend-cap" class="border-border/60 space-y-3 border-t pt-4">
					<SwitchRow
						variant="compact"
						bind:checked={spendCapEnabled}
						disabled={spendCapSave.isLoading}
						title={m.billing_spend_cap_title()}
						description={m.billing_spend_cap_description()}
					/>
					<div>
						<Label for="spend-cap-input">{m.billing_spend_cap_amount()} ({currencySymbol(currency)})</Label>
						<Input
							id="spend-cap-input"
							type="number"
							min="0.01"
							step="0.01"
							disabled={!spendCapEnabled}
							bind:value={spendCapDraftMajor}
						/>
					</div>
					{#if spendCapDirty}
						<Button disabled={spendCapSave.isLoading} onclick={saveSpendCap}>
							{m.billing_spend_cap_save()}
						</Button>
					{/if}
				</div>
			{/if}
		</div>
	</CardContent>
</Card>
