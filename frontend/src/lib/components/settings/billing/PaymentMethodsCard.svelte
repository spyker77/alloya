<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { deletePaymentMethod } from '$lib/api/generated';
	import type { PaymentMethodResponse } from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { Badge } from '$lib/components/ui/badge';
	import { Button } from '$lib/components/ui/button';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { ConfirmDialog } from '$lib/components/ui/confirm-dialog';
	import { Spinner } from '$lib/components/ui/spinner';
	import { CreditCard, Plus, Trash2 } from 'lucide-svelte';
	import { getErrorMessage } from '$lib/utils';

	interface Props {
		paymentMethods: PaymentMethodResponse[];
		isLoading: boolean;
		onDeleted: (methodId: string) => void;
		onAddClick: () => void;
	}

	let { paymentMethods, isLoading, onDeleted, onAddClick }: Props = $props();

	let showDeleteDialog = $state(false);
	let pendingMethodId = $state<string | null>(null);
	let deleteInProgress = $state<string | null>(null);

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
			onDeleted(methodId);
			toast.success(m.common_delete());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			deleteInProgress = null;
		}
	}
</script>

<Card>
	<!--
		Header carries the "+ Добавить" action on the right — matches the
		convention used by the other settings tabs (PhoneNumbers, ApiKeys,
		Team): top-right add button, no empty-state button.
	-->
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
		{#if isLoading}
			<div class="flex items-center justify-center py-12">
				<Spinner size="lg" />
			</div>
		{:else if paymentMethods.length > 0}
			<div class="space-y-3">
				{#each paymentMethods as method (method.id)}
					<div class="bg-muted/30 row-interactive flex items-center justify-between gap-3 rounded-xl p-4">
						<div class="flex min-w-0 items-center gap-3">
							<div class="bg-primary/10 shrink-0 rounded-full p-2">
								<CreditCard class="text-primary h-5 w-5" />
							</div>
							<div class="min-w-0 space-y-1">
								<div class="flex flex-wrap items-center gap-2">
									<p class="font-medium">
										{method.card_brand ?? 'Card'} •••• {method.card_last_four ?? '****'}
									</p>
									{#if method.is_default}
										<Badge variant="secondary">{m.settings_defaultmethod()}</Badge>
									{/if}
								</div>
								{#if method.card_expiry_month && method.card_expiry_year}
									<p class="text-muted-foreground text-sm">
										{m.settings_cardexpiry()}
										{String(method.card_expiry_month).padStart(2, '0')}/{method.card_expiry_year}
									</p>
								{/if}
							</div>
						</div>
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
