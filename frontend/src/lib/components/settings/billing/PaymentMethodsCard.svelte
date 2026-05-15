<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { deletePaymentMethod, setDefaultPaymentMethod } from '$lib/api/generated';
	import type { PaymentMethodResponse } from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { ConfirmDialog } from '$lib/components/ui/confirm-dialog';
	import { Spinner } from '$lib/components/ui/spinner';
	import { CreditCard, Plus, Trash2 } from 'lucide-svelte';
	import { cn, getErrorMessage } from '$lib/utils';

	interface Props {
		paymentMethods: PaymentMethodResponse[];
		isLoading: boolean;
		onDeleted: (methodId: string) => Promise<void> | void;
		onPromoted: (methodId: string) => Promise<void> | void;
		onAddClick: () => void;
	}

	let { paymentMethods, isLoading, onDeleted, onPromoted, onAddClick }: Props = $props();

	let showDeleteDialog = $state(false);
	let pendingMethodId = $state<string | null>(null);
	let deleteInProgress = $state<string | null>(null);
	let optimisticDefaultId = $state<string | null>(null);

	// Clear the optimistic override once the parent prop catches up with the server.
	$effect(() => {
		if (optimisticDefaultId !== null) {
			const current = paymentMethods.find((pm) => pm.id === optimisticDefaultId);
			if (current?.is_default) optimisticDefaultId = null;
		}
	});

	function isMethodDefault(method: PaymentMethodResponse): boolean {
		return optimisticDefaultId !== null ? method.id === optimisticDefaultId : method.is_default;
	}

	function requestDelete(methodId: string) {
		pendingMethodId = methodId;
		showDeleteDialog = true;
	}

	async function confirmDelete() {
		if (!pendingMethodId) return;
		const methodId = pendingMethodId;
		showDeleteDialog = false;
		pendingMethodId = null;
		deleteInProgress = methodId;
		try {
			await deletePaymentMethod({ path: { method_id: methodId }, throwOnError: true });
			// Wait for the parent refresh before claiming success.
			await onDeleted(methodId);
			toast.success(m.settings_payment_method_deleted());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			deleteInProgress = null;
		}
	}

	async function promoteToDefault(methodId: string) {
		optimisticDefaultId = methodId;
		try {
			await setDefaultPaymentMethod({ path: { method_id: methodId }, throwOnError: true });
			// Await the parent refresh so a failed refresh clears the optimistic override.
			await onPromoted(methodId);
			toast.success(m.settings_make_default_success());
		} catch (err) {
			optimisticDefaultId = null;
			toast.error(getErrorMessage(err, m.settings_make_default_failed()));
		}
	}
</script>

<Card>
	<CardHeader class="flex-col items-stretch gap-3 space-y-0 sm:flex-row sm:items-start sm:justify-between">
		<div class="space-y-1.5">
			<CardTitle>{m.settings_paymentmethod()}</CardTitle>
			<CardDescription>{m.settings_paymentmethoddesc()}</CardDescription>
		</div>
		<Button onclick={onAddClick}>
			<Plus class="mr-2 h-4 w-4" />
			{m.settings_addpaymentmethod()}
		</Button>
	</CardHeader>
	<CardContent>
		{#if isLoading && paymentMethods.length === 0}
			<div class="flex items-center justify-center py-12">
				<Spinner size="lg" />
			</div>
		{:else if paymentMethods.length > 0}
			<div class="space-y-3">
				{#each paymentMethods as method (method.id)}
					{@const asDefault = isMethodDefault(method)}
					<div class="flex items-center gap-2">
						<button
							type="button"
							onclick={() => !asDefault && void promoteToDefault(method.id)}
							disabled={asDefault}
							aria-pressed={asDefault}
							aria-label={asDefault ? m.settings_payment_method_is_default() : m.settings_make_default()}
							class={cn(
								'bg-muted/30 flex flex-1 items-center gap-3 rounded-xl p-4 text-left transition-colors',
								!asDefault && 'hover:bg-muted/50 cursor-pointer',
								asDefault && 'ring-primary/30 cursor-default ring-2'
							)}
						>
							<div
								class={cn(
									'h-4 w-4 shrink-0 rounded-full border-2 transition-colors',
									asDefault ? 'border-primary bg-primary ring-primary/20 ring-4' : 'border-muted-foreground/40'
								)}
							></div>
							<div class="bg-primary/10 shrink-0 rounded-full p-2">
								<CreditCard class="text-primary h-5 w-5" />
							</div>
							<div class="min-w-0 flex-1 space-y-1">
								<p class="font-medium">
									{method.card_brand ?? m.settings_payment_card_generic()} •••• {method.card_last_four ?? '****'}
								</p>
								{#if method.card_expiry_month && method.card_expiry_year}
									<p class="text-muted-foreground text-sm">
										{m.settings_cardexpiry()}
										{String(method.card_expiry_month).padStart(2, '0')}/{method.card_expiry_year}
									</p>
								{/if}
							</div>
						</button>
						<Button
							variant="ghost"
							size="sm"
							class="text-destructive hover:text-destructive hover:bg-destructive/10 shrink-0"
							disabled={deleteInProgress === method.id}
							onclick={() => requestDelete(method.id)}
						>
							{#if deleteInProgress === method.id}
								<Spinner size="sm" />
							{:else}
								<Trash2 class="h-4 w-4" />
							{/if}
						</Button>
					</div>
				{/each}
			</div>
		{:else}
			<div class="text-muted-foreground py-12 text-center">
				<CreditCard class="mx-auto mb-4 h-12 w-12 opacity-50" strokeWidth={1.5} />
				<p>{m.settings_nopaymentmethod()}</p>
			</div>
		{/if}
	</CardContent>
</Card>

<ConfirmDialog
	bind:open={showDeleteDialog}
	title={m.settings_deletemethod()}
	description={m.settings_confirmdeletepaymentmethod()}
	onConfirm={confirmDelete}
/>
