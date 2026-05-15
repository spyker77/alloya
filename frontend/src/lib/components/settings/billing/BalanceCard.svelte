<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { balanceRunway, setAutoReload, setSpendCap } from '$lib/api/generated';
	import type { BalanceRunwayResponse, SubscriptionWithPlanResponse } from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Switch } from '$lib/components/ui/switch';
	import { CreditCard } from 'lucide-svelte';
	import { formatCostMinor, getErrorMessage, minorToMajor } from '$lib/utils';
	import { unsavedChanges } from '$lib/stores/unsaved-changes.svelte';
	import { REGION } from '$lib/region';

	const AUTO_RELOAD_MIN_RUBLES = 100;

	// Server stores minor units; drafts are integer-ruble strings. Display the
	// exact stored value so we never silently round a non-round amount.
	function minorToRublesString(minor: number | null | undefined): string {
		return minor !== null && minor !== undefined ? minorToMajor(minor).toString() : '';
	}

	interface Props {
		subscription: SubscriptionWithPlanResponse | null;
		hasPaymentMethod: boolean;
		onReload: () => Promise<void> | void;
		onTopupClick: () => void;
	}

	let { subscription, hasPaymentMethod, onReload, onTopupClick }: Props = $props();

	let creditBalance = $derived(subscription?.credit_balance ?? 0);

	// Narrow currency symbol (e.g. "₽") for the amount-input labels.
	const currencySymbol =
		new Intl.NumberFormat(undefined, {
			style: 'currency',
			currency: REGION.DEFAULT_CURRENCY,
			currencyDisplay: 'narrowSymbol'
		})
			.formatToParts(0)
			.find((p) => p.type === 'currency')?.value ?? REGION.DEFAULT_CURRENCY;

	let runway = $state<BalanceRunwayResponse | null>(null);
	// Re-run whenever the balance changes (top-up, save) so the runway refreshes.
	$effect(() => {
		void subscription?.credit_balance;
		void loadRunway();
	});

	async function loadRunway() {
		try {
			runway = await balanceRunway({ throwOnError: true });
		} catch {
			runway = null;
		}
	}

	let spendCapEnabled = $state(false);
	let autoReloadEnabled = $state(false);

	let spendCapDraftRubles = $state<string>('');
	let spendCapSaving = $state(false);

	let autoReloadThresholdRubles = $state<string>('');
	let autoReloadAmountRubles = $state<string>('');
	let autoReloadSaving = $state(false);

	let persistedSpendCapEnabled = $derived(subscription?.spend_cap !== null && subscription?.spend_cap !== undefined);
	let persistedSpendCapRubles = $derived(minorToRublesString(subscription?.spend_cap));
	let persistedAutoReloadEnabled = $derived(subscription?.auto_reload_enabled ?? false);
	let persistedAutoReloadThresholdRubles = $derived(minorToRublesString(subscription?.auto_reload_threshold_minor));
	let persistedAutoReloadAmountRubles = $derived(minorToRublesString(subscription?.auto_reload_amount_minor));

	// Reseed local drafts whenever the server state changes (e.g. after save or page load).
	$effect(() => {
		spendCapEnabled = persistedSpendCapEnabled;
		spendCapDraftRubles = persistedSpendCapRubles;
	});
	$effect(() => {
		autoReloadEnabled = persistedAutoReloadEnabled;
		autoReloadThresholdRubles = persistedAutoReloadThresholdRubles;
		autoReloadAmountRubles = persistedAutoReloadAmountRubles;
	});

	let spendCapDirty = $derived(
		spendCapEnabled !== persistedSpendCapEnabled || (spendCapEnabled && spendCapDraftRubles !== persistedSpendCapRubles)
	);
	let autoReloadDirty = $derived(
		autoReloadEnabled !== persistedAutoReloadEnabled ||
			(autoReloadEnabled &&
				(autoReloadThresholdRubles !== persistedAutoReloadThresholdRubles ||
					autoReloadAmountRubles !== persistedAutoReloadAmountRubles))
	);
	let hasUnsavedChanges = $derived(spendCapDirty || autoReloadDirty);

	// Publish dirty state to the shared registry. The parent page hosts the
	// actual beforeNavigate + dialog so the guard survives tab-switch unmounts.
	$effect(() => {
		unsavedChanges.set('billing-balance', hasUnsavedChanges);
		return () => unsavedChanges.set('billing-balance', false);
	});

	// Number() (not parseInt) so "12.5" stays 12.5 and fails the integer check —
	// parseInt would silently truncate it to 12. Junk → NaN, "" → 0, both rejected.
	function isPositiveInteger(value: number): boolean {
		return Number.isFinite(value) && Number.isInteger(value) && value > 0;
	}

	async function saveSpendCap() {
		const rubles = Number(spendCapDraftRubles);
		if (spendCapEnabled && !isPositiveInteger(rubles)) {
			toast.error(m.billing_spend_cap_invalid());
			return;
		}
		spendCapSaving = true;
		try {
			await setSpendCap({
				body: { spend_cap: spendCapEnabled ? rubles * 100 : null },
				throwOnError: true
			});
			await onReload();
			await loadRunway();
			toast.success(m.common_saved());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			spendCapSaving = false;
		}
	}

	async function saveAutoReload() {
		if (autoReloadEnabled && !hasPaymentMethod) {
			toast.error(m.billing_auto_reload_requires_card());
			return;
		}
		const thresholdRubles = Number(autoReloadThresholdRubles);
		const amountRubles = Number(autoReloadAmountRubles);
		if (autoReloadEnabled && (!isPositiveInteger(thresholdRubles) || !isPositiveInteger(amountRubles))) {
			toast.error(m.billing_auto_reload_invalid());
			return;
		}
		if (autoReloadEnabled && amountRubles < AUTO_RELOAD_MIN_RUBLES) {
			toast.error(m.billing_auto_reload_amount_min({ min: AUTO_RELOAD_MIN_RUBLES }));
			return;
		}
		autoReloadSaving = true;
		try {
			await setAutoReload({
				body: {
					enabled: autoReloadEnabled,
					threshold_minor: autoReloadEnabled ? thresholdRubles * 100 : null,
					amount_minor: autoReloadEnabled ? amountRubles * 100 : null
				},
				throwOnError: true
			});
			await onReload();
			await loadRunway();
			toast.success(m.common_saved());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			autoReloadSaving = false;
		}
	}
</script>

<Card data-testid="billing-balance-card">
	<CardHeader class="flex-col items-stretch gap-3 space-y-0 sm:flex-row sm:items-start sm:justify-between">
		<div class="space-y-1.5">
			<CardTitle>{m.billing_balance_title()}</CardTitle>
			<CardDescription>{m.billing_balance_description()}</CardDescription>
		</div>
		<Button onclick={onTopupClick} data-testid="billing-topup-button">
			<CreditCard class="mr-2 h-4 w-4" />
			{m.billing_balance_topup()}
		</Button>
	</CardHeader>
	<CardContent>
		<div class="space-y-6">
			<p class="text-3xl font-bold">
				{formatCostMinor(creditBalance, REGION.DEFAULT_CURRENCY, 2)}
			</p>

			{#if runway && runway.monthly_burn_minor > 0}
				<div class="bg-muted/30 rounded-lg p-3 text-sm">
					<div class="flex justify-between gap-3">
						<span class="text-muted-foreground">{m.billing_balance_burn_label()}</span>
						<span class="font-medium">
							{m.billing_balance_burn_value({
								amount: formatCostMinor(runway.monthly_burn_minor, REGION.DEFAULT_CURRENCY, 0)
							})}
						</span>
					</div>
					{#if runway.days_remaining !== null && runway.days_remaining !== undefined}
						<div class="text-muted-foreground mt-1 text-xs">
							{m.billing_balance_runway_days({ days: runway.days_remaining })}
						</div>
					{/if}
				</div>
			{/if}

			<!-- Spend cap -->
			<div id="billing-spend-cap" class="border-border/60 space-y-3 border-t pt-4">
				<div class="flex flex-wrap items-center justify-between gap-2">
					<div>
						<p class="font-medium">{m.billing_spend_cap_title()}</p>
						<p class="text-muted-foreground text-sm">{m.billing_spend_cap_description()}</p>
					</div>
					<Switch
						checked={spendCapEnabled}
						disabled={spendCapSaving}
						onchange={(checked) => (spendCapEnabled = checked)}
						aria-label={m.billing_spend_cap_title()}
					/>
				</div>
				<div>
					<Label for="spend-cap-input">{m.billing_spend_cap_amount()} ({currencySymbol})</Label>
					<Input
						id="spend-cap-input"
						type="number"
						min="0"
						step="1"
						disabled={!spendCapEnabled}
						bind:value={spendCapDraftRubles}
					/>
				</div>
				{#if spendCapDirty}
					<Button disabled={spendCapSaving} onclick={saveSpendCap}>
						{m.billing_spend_cap_save()}
					</Button>
				{/if}
			</div>

			<!-- Auto-reload -->
			<div class="border-border/60 space-y-3 border-t pt-4">
				<div class="flex flex-wrap items-center justify-between gap-2">
					<div>
						<p class="font-medium">{m.billing_auto_reload_title()}</p>
						<p class="text-muted-foreground text-sm">{m.billing_auto_reload_description()}</p>
					</div>
					<Switch
						checked={autoReloadEnabled}
						disabled={autoReloadSaving || !hasPaymentMethod}
						onchange={(checked) => (autoReloadEnabled = checked)}
						aria-label={m.billing_auto_reload_title()}
					/>
				</div>
				{#if !hasPaymentMethod}
					<p class="text-muted-foreground text-sm italic">{m.billing_auto_reload_requires_card()}</p>
				{/if}
				<div class="grid gap-3 md:grid-cols-2">
					<div>
						<Label for="auto-reload-threshold">{m.billing_auto_reload_threshold()} ({currencySymbol})</Label>
						<Input
							id="auto-reload-threshold"
							type="number"
							min="0"
							step="1"
							disabled={!autoReloadEnabled}
							bind:value={autoReloadThresholdRubles}
						/>
					</div>
					<div>
						<Label for="auto-reload-amount">{m.billing_auto_reload_amount()} ({currencySymbol})</Label>
						<Input
							id="auto-reload-amount"
							type="number"
							min="100"
							step="1"
							disabled={!autoReloadEnabled}
							bind:value={autoReloadAmountRubles}
						/>
					</div>
				</div>
				{#if autoReloadDirty}
					<Button disabled={autoReloadSaving} onclick={saveAutoReload}>
						{m.billing_auto_reload_save()}
					</Button>
				{/if}
			</div>
		</div>
	</CardContent>
</Card>
