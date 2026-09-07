<script lang="ts">
	import * as m from '$lib/i18n/messages-dashboard';
	import type { PaymentResponse } from '$lib/api/generated';
	import { StatusBadge } from '$lib/components/ui/status-badge';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { SectionEmpty } from '$lib/components/ui/empty-state';
	import { SortableTableHead, Table, TableBody, TableCell, TableHeader, TableRow } from '$lib/components/ui/table';
	import { SkeletonTable } from '$lib/components/ui/skeleton';
	import { CreditCard } from '@lucide/svelte';
	import { applySortDirection, formatCostMinor, formatDate, toggleSort, type SortDirection } from '$lib/utils';
	import { paymentAmount, paymentPurpose } from './helpers';

	interface Props {
		recentPayments: PaymentResponse[];
		isLoading: boolean;
	}

	let { recentPayments, isLoading }: Props = $props();

	type SortColumn = 'date' | 'amount' | 'status' | 'purpose';
	let sortColumn = $state<SortColumn | null>('date');
	let sortDirection = $state<SortDirection>('desc');

	function handleSort(column: SortColumn) {
		const result = toggleSort(sortColumn, sortDirection, column, ['date']);
		sortColumn = result.column;
		sortDirection = result.direction;
	}

	function rowTimestamp(p: PaymentResponse): string {
		return p.paid_at ?? p.created_at;
	}

	function paymentTooltip(p: PaymentResponse): string | undefined {
		return p.description?.trim() || undefined;
	}

	const sortedPayments = $derived.by(() => {
		if (!sortColumn) return recentPayments;
		return [...recentPayments].sort((a, b) => {
			let comparison = 0;
			switch (sortColumn) {
				case 'date':
					comparison = rowTimestamp(a).localeCompare(rowTimestamp(b));
					break;
				case 'amount':
					comparison = paymentAmount(a) - paymentAmount(b);
					break;
				case 'status':
					comparison = a.status.localeCompare(b.status);
					break;
				case 'purpose':
					comparison = paymentPurpose(a).localeCompare(paymentPurpose(b));
					break;
			}
			return applySortDirection(comparison, sortDirection);
		});
	});
</script>

{#snippet amountDetails(payment: PaymentResponse)}
	<div class="space-y-1 tabular-nums">
		<p class="font-medium">
			{payment.reconciliation_required && payment.received_amount === null
				? m.settings_payment_requested({ amount: formatCostMinor(payment.amount, payment.currency, 2) })
				: formatCostMinor(paymentAmount(payment), payment.currency, 2)}
		</p>
		{#if payment.received_amount !== null && payment.received_amount !== payment.amount}
			<p class="text-muted-foreground text-xs">
				{m.settings_payment_requested({ amount: formatCostMinor(payment.amount, payment.currency, 2) })}
			</p>
		{/if}
		{#if payment.refunded_amount > 0}
			<p class="text-muted-foreground text-xs">
				{m.settings_payment_refunded({ amount: formatCostMinor(payment.refunded_amount, payment.currency, 2) })}
			</p>
		{/if}
		{#if payment.plan_id && payment.wallet_credit_minor > 0}
			<p class="text-muted-foreground text-xs">
				{m.settings_payment_balance_credit({
					amount: formatCostMinor(payment.wallet_credit_minor, payment.currency, 2)
				})}
			</p>
		{/if}
		{#if payment.reconciliation_required}
			<div class="mt-2 max-w-sm space-y-1 text-xs whitespace-normal" data-testid="payment-reconciliation">
				<p class="text-warning-700 font-medium">{m.settings_payment_reconciliation_title()}</p>
				<p class="text-muted-foreground">{m.settings_payment_reconciliation_description()}</p>
			</div>
		{/if}
	</div>
{/snippet}

<Card>
	<CardHeader>
		<CardTitle>{m.settings_paymenthistory()}</CardTitle>
		<CardDescription>{m.settings_paymenthistorydesc()}</CardDescription>
	</CardHeader>
	<CardContent>
		{#if isLoading}
			<SkeletonTable columns={4} />
		{:else if sortedPayments.length > 0}
			<div class="grid grid-cols-1 gap-3 md:hidden">
				{#each sortedPayments as payment (payment.id)}
					<Card>
						<CardContent class="p-4">
							<div class="flex items-start justify-between gap-3">
								<div class="min-w-0 flex-1">
									{@render amountDetails(payment)}
									<p class="text-muted-foreground mt-1 text-xs">
										{formatDate(rowTimestamp(payment))}
									</p>
								</div>
								<div class="flex flex-col items-end gap-1.5">
									<StatusBadge kind="payment" status={payment.status} />
									<span class="text-muted-foreground text-xs" title={paymentTooltip(payment)}>
										{paymentPurpose(payment)}
									</span>
								</div>
							</div>
						</CardContent>
					</Card>
				{/each}
			</div>
			<div class="hidden overflow-x-auto md:block">
				<Table>
					<TableHeader>
						<TableRow>
							<SortableTableHead
								column="date"
								label={m.settings_paymentdate()}
								{sortColumn}
								{sortDirection}
								ontoggle={handleSort}
							/>
							<SortableTableHead
								column="amount"
								label={m.settings_paymentamount()}
								{sortColumn}
								{sortDirection}
								ontoggle={handleSort}
							/>
							<SortableTableHead
								column="status"
								label={m.settings_paymentstatus()}
								{sortColumn}
								{sortDirection}
								ontoggle={handleSort}
							/>
							<SortableTableHead
								column="purpose"
								label={m.settings_paymentpurpose()}
								{sortColumn}
								{sortDirection}
								ontoggle={handleSort}
							/>
						</TableRow>
					</TableHeader>
					<TableBody>
						{#each sortedPayments as payment (payment.id)}
							<TableRow>
								<TableCell>{formatDate(rowTimestamp(payment))}</TableCell>
								<TableCell class="font-medium">
									{@render amountDetails(payment)}
								</TableCell>
								<TableCell>
									<StatusBadge kind="payment" status={payment.status} />
								</TableCell>
								<TableCell class="text-muted-foreground">
									<span title={paymentTooltip(payment)}>{paymentPurpose(payment)}</span>
								</TableCell>
							</TableRow>
						{/each}
					</TableBody>
				</Table>
			</div>
		{:else}
			<SectionEmpty icon={CreditCard} title={m.settings_nopayments()} />
		{/if}
	</CardContent>
</Card>
