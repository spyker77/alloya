<script lang="ts">
	import * as m from '#lib/i18n/messages-dashboard.js';
	import type { PaymentResponse } from '#lib/api/generated/index.js';
	import { StatusBadge } from '#lib/components/ui/status-badge/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import { SectionEmpty } from '#lib/components/ui/empty-state/index.js';
	import {
		SortableTableHead,
		Table,
		TableBody,
		TableCell,
		TableHeader,
		TableRow
	} from '#lib/components/ui/table/index.js';
	import { SkeletonTable } from '#lib/components/ui/skeleton/index.js';
	import { CreditCard } from '@lucide/svelte';
	import { applySortDirection, formatCostMinor, formatDate, toggleSort, type SortDirection } from '#lib/utils/index.js';
	import { paymentAmount, paymentPurpose } from './helpers';

	interface Props {
		recentPayments: PaymentResponse[];
		isLoading: boolean;
		checkingPaymentId?: string | null;
		checkedPaymentId?: string | null;
		blockingPaymentId?: string;
		onCheckStatus?: (paymentId: string) => void;
	}

	let { recentPayments, isLoading, checkingPaymentId, checkedPaymentId, blockingPaymentId, onCheckStatus }: Props =
		$props();

	const recoveryLabels = {
		awaiting_payment: m.settings_payment_awaiting,
		processing: m.settings_payment_processing,
		authentication_required: m.settings_payment_authentication,
		awaiting_confirmation: m.settings_payment_confirmation,
		paid: m.settings_payment_paid,
		declined: m.settings_payment_declined,
		failed: m.settings_payment_failed
	} satisfies Record<NonNullable<PaymentResponse['recovery']>['state'], () => string>;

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
		return [...recentPayments].sort((a, b) => {
			if (a.id === blockingPaymentId) return -1;
			if (b.id === blockingPaymentId) return 1;
			if (!sortColumn) return 0;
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

{#snippet paymentStatus(payment: PaymentResponse)}
	{#if payment.recovery}
		{@const recovery = payment.recovery}
		<div class="max-w-sm space-y-2 whitespace-normal">
			<Badge
				variant={recovery.state === 'paid'
					? 'success'
					: recovery.state === 'declined' || recovery.state === 'failed'
						? 'error'
						: 'warning'}
			>
				{recoveryLabels[recovery.state]()}
			</Badge>
			{#if recovery.state === 'authentication_required'}
				<p class="text-muted-foreground text-xs">{m.settings_payment_authentication_help()}</p>
			{:else if recovery.state === 'awaiting_confirmation' || recovery.state === 'processing'}
				<p class="text-muted-foreground text-xs">{m.settings_payment_confirmation_help()}</p>
			{:else if recovery.state === 'declined'}
				<p class="text-muted-foreground text-xs">{m.settings_payment_declined_help()}</p>
			{/if}
			<div class="flex flex-wrap gap-2">
				{#if recovery.action_url && recovery.action}
					<Button href={recovery.action_url} target="_blank" rel="noopener noreferrer" size="sm" variant="outline">
						{recovery.action === 'open_invoice' ? m.settings_payment_invoice() : m.settings_payment_open()}
					</Button>
				{/if}
				{#if recovery.can_check_status && onCheckStatus}
					<Button
						size="sm"
						variant="outline"
						disabled={!!checkingPaymentId}
						aria-busy={checkingPaymentId === payment.id}
						onclick={() => onCheckStatus?.(payment.id)}
					>
						{m.settings_payment_check()}
					</Button>
				{/if}
			</div>
			{#if (recovery.can_check_status && onCheckStatus) || checkedPaymentId === payment.id}
				<p class="text-muted-foreground min-h-lh text-xs" role="status">
					{#if checkingPaymentId === payment.id}{m.settings_payment_checking()}{:else if checkedPaymentId === payment.id}{m.settings_payment_checked()}{/if}
				</p>
			{/if}
		</div>
	{:else}
		<StatusBadge kind="payment" status={payment.status} />
	{/if}
{/snippet}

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

<Card id="billing-payment-history">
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
							<div class="grid min-w-0 grid-cols-1 gap-3 wrap-anywhere">
								<div class="min-w-0">
									{@render amountDetails(payment)}
									<p class="text-muted-foreground mt-1 text-xs">
										{formatDate(rowTimestamp(payment))}
									</p>
								</div>
								<div class="min-w-0 space-y-1.5">
									{@render paymentStatus(payment)}
									<p class="text-muted-foreground text-xs" title={paymentTooltip(payment)}>
										{paymentPurpose(payment)}
									</p>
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
									{@render paymentStatus(payment)}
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
