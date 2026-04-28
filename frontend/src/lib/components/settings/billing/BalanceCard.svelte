<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { balanceRunway, setAutoReload, setSpendCap } from '$lib/api/generated';
	import type { BalanceRunwayResponse, SubscriptionWithPlanResponse } from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Switch } from '$lib/components/ui/switch';
	import { CreditCard } from 'lucide-svelte';
	import { formatCostMinor, getErrorMessage } from '$lib/utils';
	import { unsavedChanges } from '$lib/stores/unsaved-changes.svelte';

	interface Props {
		subscription: SubscriptionWithPlanResponse | null;
		hasPaymentMethod: boolean;
		onReload: () => Promise<void> | void;
		onTopupClick: () => void;
	}

	let { subscription, hasPaymentMethod, onReload, onTopupClick }: Props = $props();

	let creditBalance = $derived(subscription?.credit_balance ?? 0);

	// Runway = balance ÷ monthly burn from active rented + BYOC FWD numbers.
	// Shown only when burn > 0 — BYOC SIP customers don't see it because their
	// numbers don't draw on our wallet.
	let runway = $state<BalanceRunwayResponse | null>(null);
	$effect(() => {
		void loadRunway();
	});

	async function loadRunway() {
		try {
			runway = await balanceRunway({ throwOnError: true });
		} catch {
			runway = null;
		}
	}

	// Client-side "enabled" drafts. Seeded from the server state on change, but
	// users can flip them freely without the toggle saving on its own — saves
	// happen only when the user hits "Сохранить". Previously these were derived
	// directly from server state, which created a deadlock: the inputs were
	// gated on server-state "enabled", so users couldn't type a value before
	// the toggle flipped on.
	let spendCapEnabled = $state(false);
	let autoReloadEnabled = $state(false);

	let spendCapDraftRubles = $state<string>('');
	let spendCapSaving = $state(false);

	let autoReloadThresholdRubles = $state<string>('');
	let autoReloadAmountRubles = $state<string>('');
	let autoReloadSaving = $state(false);

	let persistedSpendCapEnabled = $derived(subscription?.spend_cap !== null && subscription?.spend_cap !== undefined);
	let persistedSpendCapRubles = $derived(
		subscription?.spend_cap !== null && subscription?.spend_cap !== undefined
			? Math.floor(subscription.spend_cap / 100).toString()
			: ''
	);
	let persistedAutoReloadEnabled = $derived(subscription?.auto_reload_enabled ?? false);
	let persistedAutoReloadThresholdRubles = $derived(
		subscription?.auto_reload_threshold_minor !== null && subscription?.auto_reload_threshold_minor !== undefined
			? Math.floor(subscription.auto_reload_threshold_minor / 100).toString()
			: ''
	);
	let persistedAutoReloadAmountRubles = $derived(
		subscription?.auto_reload_amount_minor !== null && subscription?.auto_reload_amount_minor !== undefined
			? Math.floor(subscription.auto_reload_amount_minor / 100).toString()
			: ''
	);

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

	async function saveSpendCap() {
		const rubles = parseInt(spendCapDraftRubles || '0', 10);
		if (spendCapEnabled && rubles <= 0) {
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
		const threshold = parseInt(autoReloadThresholdRubles || '0', 10) * 100;
		const amount = parseInt(autoReloadAmountRubles || '0', 10) * 100;
		if (autoReloadEnabled && (threshold <= 0 || amount <= 0)) {
			toast.error(m.billing_auto_reload_invalid());
			return;
		}
		autoReloadSaving = true;
		try {
			await setAutoReload({
				body: {
					enabled: autoReloadEnabled,
					threshold_minor: autoReloadEnabled ? threshold : null,
					amount_minor: autoReloadEnabled ? amount : null
				},
				throwOnError: true
			});
			await onReload();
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
				{formatCostMinor(creditBalance, 'RUB', 2)}
			</p>

			{#if runway && runway.monthly_burn_minor > 0}
				<div class="bg-muted/30 border-border/50 rounded-lg border p-3 text-sm">
					<div class="flex justify-between gap-3">
						<span class="text-muted-foreground">{m.billing_balance_burn_label()}</span>
						<span class="font-medium">
							{m.billing_balance_burn_value({
								amount: formatCostMinor(runway.monthly_burn_minor, 'RUB', 0)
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
				<div class="flex flex-wrap items-end gap-2">
					<div class="flex-1">
						<Label for="spend-cap-input">{m.billing_spend_cap_amount()} (₽)</Label>
						<Input
							id="spend-cap-input"
							type="number"
							min="0"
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
						<Label for="auto-reload-threshold">{m.billing_auto_reload_threshold()} (₽)</Label>
						<Input
							id="auto-reload-threshold"
							type="number"
							min="0"
							disabled={!autoReloadEnabled}
							bind:value={autoReloadThresholdRubles}
						/>
					</div>
					<div>
						<Label for="auto-reload-amount">{m.billing_auto_reload_amount()} (₽)</Label>
						<Input
							id="auto-reload-amount"
							type="number"
							min="100"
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
