<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import type { PaymentResponse } from '$lib/api/generated';
	import { Badge } from '$lib/components/ui/badge';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Spinner } from '$lib/components/ui/spinner';
	import { SortableTableHead, Table, TableBody, TableCell, TableHeader, TableRow } from '$lib/components/ui/table';
	import { CreditCard } from 'lucide-svelte';
	import { formatCost, formatDate, minorToMajor, toggleSort, type SortDirection } from '$lib/utils';
	import { getStatusBadgeVariant } from '$lib/constants';
	import { paymentStatusLabel } from '$lib/i18n/lookups';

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

	// Derives a localized purpose label from structural context. Backend
	// ``description`` is often English-only free-text from provider webhooks,
	// so it would leak into a Russian UI if used as the primary label — we
	// expose it as a tooltip instead (see ``paymentTooltip``) so power users
	// still have the raw detail on hover.
	function paymentPurpose(p: PaymentResponse): string {
		if (p.subscription_id) return m.settings_paymentpurpose_subscription();
		return m.settings_paymentpurpose_topup();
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
					comparison = a.amount - b.amount;
					break;
				case 'status':
					comparison = a.status.localeCompare(b.status);
					break;
				case 'purpose':
					comparison = paymentPurpose(a).localeCompare(paymentPurpose(b));
					break;
			}
			return sortDirection === 'desc' ? -comparison : comparison;
		});
	});
</script>

<Card>
	<CardHeader>
		<CardTitle>{m.settings_paymenthistory()}</CardTitle>
		<CardDescription>{m.settings_paymenthistorydesc()}</CardDescription>
	</CardHeader>
	<CardContent>
		{#if isLoading}
			<div class="flex items-center justify-center py-12">
				<Spinner size="lg" />
			</div>
		{:else if sortedPayments.length > 0}
			<!-- Mobile card view -->
			<div class="grid gap-3 md:hidden">
				{#each sortedPayments as payment (payment.id)}
					<Card>
						<CardContent class="p-4">
							<div class="flex items-start justify-between gap-3">
								<div class="min-w-0 flex-1">
									<p class="font-medium">
										{formatCost(minorToMajor(payment.amount), payment.currency, 0)}
									</p>
									<p class="text-muted-foreground mt-1 text-xs">
										{formatDate(rowTimestamp(payment))}
									</p>
								</div>
								<div class="flex flex-col items-end gap-1.5">
									<Badge variant={getStatusBadgeVariant(payment.status)}>
										{paymentStatusLabel(payment.status)}
									</Badge>
									<span class="text-muted-foreground text-xs" title={paymentTooltip(payment)}>
										{paymentPurpose(payment)}
									</span>
								</div>
							</div>
						</CardContent>
					</Card>
				{/each}
			</div>
			<!-- Desktop table view -->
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
									{formatCost(minorToMajor(payment.amount), payment.currency, 0)}
								</TableCell>
								<TableCell>
									<Badge variant={getStatusBadgeVariant(payment.status)}>
										{paymentStatusLabel(payment.status)}
									</Badge>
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
			<div class="text-muted-foreground py-12 text-center">
				<CreditCard class="mx-auto mb-4 h-12 w-12 opacity-50" strokeWidth={1.5} />
				<p>{m.settings_nopayments()}</p>
			</div>
		{/if}
	</CardContent>
</Card>
