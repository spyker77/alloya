<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { page } from '$app/state';
	import { getPartnerStats } from '$lib/api/generated';
	import type { PartnerAccrued, PartnerStatementOut } from '$lib/api/generated';
	import { applySortDirection, toggleSort, type SortDirection } from '$lib/utils';
	import { CopyButton } from '$lib/components/ui/copy-button';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { StatCard, StatCardSkeleton } from '$lib/components/ui/stat-card';
	import { Button } from '$lib/components/ui/button';
	import { Badge } from '$lib/components/ui/badge';
	import { Input } from '$lib/components/ui/input';
	import {
		SortableTableHead,
		Table,
		TableBody,
		TableCell,
		TableHead,
		TableHeader,
		TableRow
	} from '$lib/components/ui/table';
	import { formatCostMinor, parseUTCDate } from '$lib/utils/format';
	import { downloadCsv } from '$lib/utils/csv';
	import { getLocale } from '$lib/i18n/runtime';
	import { plural } from '$lib/i18n/plural';
	import { createResource } from '$lib/utils/resource.svelte';
	import { LoadError } from '$lib/components/ui/load-error';
	import { SectionEmpty } from '$lib/components/ui/empty-state';
	import { MobileSortSelector } from '$lib/components/ui/mobile-sort-selector';
	import { STARTER_BONUS_PCT } from '$lib/data/partner-tiers';
	import { Award, Download, Receipt, TrendingUp, Users } from '@lucide/svelte';

	const load = createResource(() => getPartnerStats({ throwOnError: true }), {
		immediate: true,
		onError: () => m.errors_loadingdata(),
		toast: true
	});
	const stats = $derived(load.data);

	type CustomerSortColumn = 'customer' | 'share' | 'spend' | 'commission';
	let customerSortColumn = $state<CustomerSortColumn | null>(null);
	let customerSortDirection = $state<SortDirection>('asc');

	function handleCustomerSort(column: CustomerSortColumn) {
		const result = toggleSort(customerSortColumn, customerSortDirection, column, ['spend', 'commission']);
		customerSortColumn = result.column;
		customerSortDirection = result.direction;
	}

	function sortedCustomers<T extends { label: string; share: number; month_spend: number; commission: number }>(
		customers: T[]
	): T[] {
		if (!customerSortColumn) return customers;
		return [...customers].sort((a, b) => {
			let comparison = 0;
			switch (customerSortColumn) {
				case 'customer':
					comparison = a.label.localeCompare(b.label);
					break;
				case 'share':
					comparison = a.share - b.share;
					break;
				case 'spend':
					comparison = a.month_spend - b.month_spend;
					break;
				case 'commission':
					comparison = a.commission - b.commission;
					break;
			}
			return applySortDirection(comparison, customerSortDirection);
		});
	}

	type StatementSortColumn = 'period' | 'amount' | 'status';
	let statementSortColumn = $state<StatementSortColumn | null>(null);
	let statementSortDirection = $state<SortDirection>('asc');

	function handleStatementSort(column: StatementSortColumn) {
		const result = toggleSort(statementSortColumn, statementSortDirection, column, ['period', 'amount']);
		statementSortColumn = result.column;
		statementSortDirection = result.direction;
	}

	const sortedStatements = $derived.by(() => {
		const list = stats?.statements ?? [];
		if (!statementSortColumn) return list;
		return [...list].sort((a, b) => {
			let comparison = 0;
			switch (statementSortColumn) {
				case 'period':
					comparison = a.period_key.localeCompare(b.period_key);
					break;
				case 'amount':
					comparison = a.payable_minor - b.payable_minor;
					break;
				case 'status':
					comparison = (a.paid_at ?? '').localeCompare(b.paid_at ?? '');
					break;
			}
			return applySortDirection(comparison, statementSortDirection);
		});
	});

	const tierLabel = (key: string): string =>
		key === 'strategist'
			? m.partner_tier_strategist()
			: key === 'integrator'
				? m.partner_tier_integrator()
				: m.partner_tier_consultant();

	const referralLink = $derived(stats ? `${page.url.origin}/referral?code=${stats.referral_code}` : '');

	const progressPct = (acc: PartnerAccrued): number =>
		acc.next_threshold && acc.next_threshold > 0
			? Math.min(100, Math.round((acc.active_mrr / acc.next_threshold) * 100))
			: 100;

	const periodLabel = (key: string): string =>
		new Date(`${key}-01T00:00:00Z`).toLocaleDateString(getLocale(), {
			month: 'long',
			year: 'numeric',
			timeZone: 'UTC'
		});

	const periodDayLabel = (iso: string): string =>
		parseUTCDate(iso).toLocaleDateString(getLocale(), { day: 'numeric', month: 'long', year: 'numeric' });

	function bonusLabel(expiresAt: string): string {
		const days = Math.max(0, Math.ceil((parseUTCDate(expiresAt).getTime() - Date.now()) / 86_400_000));
		return `${m.partner_starterbonus()} +${STARTER_BONUS_PCT * 100} п.п. · ещё ${days} ${plural(days, { one: 'день', few: 'дня', many: 'дней', other: 'дней' })}`;
	}

	const moneyCsv = (minor: number): string => (minor / 100).toFixed(2);

	function downloadStatements() {
		if (!stats || stats.statements.length === 0) return;
		const headers = [
			m.partner_col_period(),
			m.partner_col_currency(),
			m.partner_col_amount(),
			m.partner_col_carry(),
			m.partner_col_payable(),
			m.partner_col_status(),
			m.partner_col_paiddate()
		];
		const rows = stats.statements.map((s) => [
			s.period_key,
			s.currency,
			moneyCsv(s.gross_commission),
			moneyCsv(s.carry_in_minor),
			moneyCsv(s.payable_minor),
			s.status === 'paid' ? m.partner_status_paid() : m.partner_status_confirmed(),
			s.paid_at ? s.paid_at.slice(0, 10) : ''
		]);
		downloadCsv('alloya-partner-statements.csv', headers, rows);
	}

	function downloadStatementItems(s: PartnerStatementOut) {
		const headers = [
			m.partner_col_customer(),
			m.partner_col_share(),
			m.partner_col_spend(),
			m.partner_col_commission()
		];
		const rows = s.customers.map((c) => [
			c.label,
			`${Math.round(c.share * 100)}%`,
			moneyCsv(c.month_spend),
			moneyCsv(c.commission)
		]);
		downloadCsv(`alloya-partner-statement-${s.period_key}-${s.currency}.csv`, headers, rows);
	}
</script>

{#snippet statementAmount(statement: PartnerStatementOut)}
	<div class="space-y-1 tabular-nums">
		<p class="font-medium">{formatCostMinor(statement.payable_minor, statement.currency, 2)}</p>
		{#if statement.carry_in_minor !== 0}
			<p class="text-muted-foreground text-xs font-normal whitespace-normal">
				{m.partner_carry_breakdown({
					gross: formatCostMinor(statement.gross_commission, statement.currency, 2),
					carry: formatCostMinor(Math.abs(statement.carry_in_minor), statement.currency, 2)
				})}
			</p>
		{/if}
	</div>
{/snippet}

{#snippet statementStatus(statement: PartnerStatementOut)}
	<Badge variant={statement.status === 'paid' ? 'success' : 'secondary'}>
		{statement.status === 'paid' ? m.partner_status_paid() : m.partner_status_confirmed()}
	</Badge>
{/snippet}

{#if stats}
	<div class="space-y-6">
		<Card>
			<CardHeader>
				<CardTitle>{m.partner_referrallink()}</CardTitle>
				<CardDescription>{m.partner_referralhint()}</CardDescription>
			</CardHeader>
			<CardContent>
				<div class="flex flex-col gap-2 sm:flex-row">
					<Input value={referralLink} readonly class="font-mono text-sm" />
					<CopyButton text={referralLink} label={m.partner_copy()} variant="default" size="default" class="shrink-0" />
				</div>
			</CardContent>
		</Card>

		{#each stats.accrued as acc (acc.currency)}
			<div class="space-y-4">
				{#if stats.accrued.length > 1}
					<h3 class="text-muted-foreground text-sm font-medium">{acc.currency}</h3>
				{/if}
				<div class="grid gap-4 @xl:grid-cols-2">
					<StatCard title={m.partner_tier()} icon={Award}>
						{#snippet value()}{tierLabel(acc.tier)}{/snippet}
						{#snippet subtitle()}
							<p class="text-muted-foreground text-sm">{Math.round(acc.base_share * 100)}% — {m.partner_share()}</p>
							{#if acc.bonus_expires_at}
								<p class="mt-1"><Badge variant="secondary">{bonusLabel(acc.bonus_expires_at)}</Badge></p>
							{/if}
							{#if acc.protected_until && acc.retain_threshold !== null}
								<p class="mt-1">
									<Badge variant="secondary">
										{m.partner_levelhelduntil(periodDayLabel(acc.protected_until))}
									</Badge>
								</p>
								<p class="text-muted-foreground mt-2 text-xs">
									{m.partner_leveltoregain(formatCostMinor(acc.retain_threshold, acc.currency, 2))}
								</p>
							{:else if acc.next_threshold !== null}
								<div class="mt-2 space-y-1">
									<div
										class="bg-muted h-2 overflow-hidden rounded-full"
										role="progressbar"
										aria-valuenow={progressPct(acc)}
										aria-valuemin={0}
										aria-valuemax={100}
										aria-label={m.partner_tonexttier()}
									>
										<div class="bg-primary h-full rounded-full" style="width: {progressPct(acc)}%"></div>
									</div>
									{#if acc.active_mrr >= acc.next_threshold}
										<p class="text-xs font-medium text-emerald-600 dark:text-emerald-400">
											{m.partner_levelrisesnextmonth()}
										</p>
									{:else}
										<p class="text-muted-foreground text-xs">
											{formatCostMinor(acc.next_threshold - acc.active_mrr, acc.currency, 2)}
											{m.partner_tonexttier()}
										</p>
									{/if}
								</div>
							{:else}
								<p class="text-muted-foreground mt-2 text-xs">{m.partner_toptier()}</p>
							{/if}
						{/snippet}
					</StatCard>
					<StatCard title={m.partner_accrued()} icon={TrendingUp}>
						{#snippet value()}{formatCostMinor(acc.gross_commission, acc.currency, 2)}{/snippet}
						{#snippet subtitle()}<p class="text-muted-foreground mt-1 text-xs">
								{m.partner_accrued_estimate()}
							</p>{/snippet}
					</StatCard>
				</div>

				<Card>
					<CardHeader>
						<CardTitle>{m.partner_customers()}</CardTitle>
						<CardDescription>{m.partner_customershint()}</CardDescription>
					</CardHeader>
					<CardContent>
						{#if acc.customers.length === 0}
							<SectionEmpty icon={Users} title={m.partner_nocustomers()} />
						{:else}
							<div class="md:hidden" data-testid="partner-mobile-customers">
								<MobileSortSelector
									options={[
										{ column: 'default', direction: 'asc', label: m.common_default() },
										{ column: 'customer', direction: 'asc', label: m.partner_col_customer() + ' ↑' },
										{ column: 'customer', direction: 'desc', label: m.partner_col_customer() + ' ↓' },
										{ column: 'share', direction: 'desc', label: m.partner_col_share() + ' ↓' },
										{ column: 'share', direction: 'asc', label: m.partner_col_share() + ' ↑' },
										{ column: 'spend', direction: 'desc', label: m.partner_col_spend() + ' ↓' },
										{ column: 'spend', direction: 'asc', label: m.partner_col_spend() + ' ↑' },
										{ column: 'commission', direction: 'desc', label: m.partner_col_commission() + ' ↓' },
										{ column: 'commission', direction: 'asc', label: m.partner_col_commission() + ' ↑' }
									]}
									sortColumn={customerSortColumn}
									sortDirection={customerSortDirection}
									onSortChange={(column, direction) => {
										customerSortColumn = column === 'default' ? null : (column as CustomerSortColumn);
										customerSortDirection = direction;
									}}
								/>
								<div class="grid grid-cols-1 gap-3">
									{#each sortedCustomers(acc.customers) as customer (customer.label)}
										<Card data-testid="partner-customer-card">
											<CardContent class="space-y-3 p-4">
												<p class="font-medium break-words">{customer.label}</p>
												<dl class="space-y-2 text-sm">
													<div class="flex flex-wrap justify-between gap-x-3 gap-y-1">
														<dt class="text-muted-foreground">{m.partner_col_share()}</dt>
														<dd class="tabular-nums">{Math.round(customer.share * 100)}%</dd>
													</div>
													<div class="flex flex-wrap justify-between gap-x-3 gap-y-1">
														<dt class="text-muted-foreground">{m.partner_col_spend()}</dt>
														<dd class="tabular-nums">{formatCostMinor(customer.month_spend, acc.currency, 2)}</dd>
													</div>
													<div class="flex flex-wrap justify-between gap-x-3 gap-y-1">
														<dt class="text-muted-foreground">{m.partner_col_commission()}</dt>
														<dd class="font-medium tabular-nums">
															{formatCostMinor(customer.commission, acc.currency, 2)}
														</dd>
													</div>
												</dl>
											</CardContent>
										</Card>
									{/each}
								</div>
							</div>
							<div class="hidden md:block">
								<Table>
									<TableHeader>
										<TableRow>
											<SortableTableHead
												column="customer"
												label={m.partner_col_customer()}
												sortColumn={customerSortColumn}
												sortDirection={customerSortDirection}
												ontoggle={handleCustomerSort}
											/>
											<SortableTableHead
												class="text-right"
												column="share"
												label={m.partner_col_share()}
												sortColumn={customerSortColumn}
												sortDirection={customerSortDirection}
												ontoggle={handleCustomerSort}
											/>
											<SortableTableHead
												class="text-right"
												column="spend"
												label={m.partner_col_spend()}
												sortColumn={customerSortColumn}
												sortDirection={customerSortDirection}
												ontoggle={handleCustomerSort}
											/>
											<SortableTableHead
												class="text-right"
												column="commission"
												label={m.partner_col_commission()}
												sortColumn={customerSortColumn}
												sortDirection={customerSortDirection}
												ontoggle={handleCustomerSort}
											/>
										</TableRow>
									</TableHeader>
									<TableBody>
										{#each sortedCustomers(acc.customers) as c (c.label)}
											<TableRow>
												<TableCell>{c.label}</TableCell>
												<TableCell class="text-right">{Math.round(c.share * 100)}%</TableCell>
												<TableCell class="text-right">{formatCostMinor(c.month_spend, acc.currency, 2)}</TableCell>
												<TableCell class="text-right font-medium"
													>{formatCostMinor(c.commission, acc.currency, 2)}</TableCell
												>
											</TableRow>
										{/each}
									</TableBody>
								</Table>
							</div>
						{/if}
					</CardContent>
				</Card>
			</div>
		{/each}

		<Card>
			<CardHeader class="flex-col items-stretch gap-3 space-y-0 sm:flex-row sm:items-start sm:justify-between">
				<div class="space-y-1.5">
					<CardTitle>{m.partner_statements()}</CardTitle>
					<CardDescription>{m.partner_statementshint()}</CardDescription>
				</div>
				{#if stats.statements.length > 0}
					<Button variant="outline" size="sm" onclick={downloadStatements}>
						<Download class="mr-2 h-4 w-4" />{m.partner_downloadcsv()}
					</Button>
				{/if}
			</CardHeader>
			<CardContent>
				{#if stats.statements.length === 0}
					<SectionEmpty icon={Receipt} title={m.partner_nostatements()} />
				{:else}
					<div class="md:hidden" data-testid="partner-mobile-statements">
						<MobileSortSelector
							options={[
								{ column: 'default', direction: 'asc', label: m.common_default() },
								{ column: 'period', direction: 'desc', label: m.partner_col_period() + ' ↓' },
								{ column: 'period', direction: 'asc', label: m.partner_col_period() + ' ↑' },
								{ column: 'amount', direction: 'desc', label: m.partner_col_payable() + ' ↓' },
								{ column: 'amount', direction: 'asc', label: m.partner_col_payable() + ' ↑' },
								{ column: 'status', direction: 'asc', label: m.partner_col_status() + ' ↑' },
								{ column: 'status', direction: 'desc', label: m.partner_col_status() + ' ↓' }
							]}
							sortColumn={statementSortColumn}
							sortDirection={statementSortDirection}
							onSortChange={(column, direction) => {
								statementSortColumn = column === 'default' ? null : (column as StatementSortColumn);
								statementSortDirection = direction;
							}}
						/>
						<div class="grid grid-cols-1 gap-3">
							{#each sortedStatements as statement (statement.period_key + statement.currency)}
								<Card data-testid="partner-statement-card">
									<CardContent class="space-y-3 p-4">
										<div class="flex flex-wrap items-start justify-between gap-2">
											<p class="font-medium capitalize">{periodLabel(statement.period_key)}</p>
											{@render statementStatus(statement)}
										</div>
										<div class="space-y-1 text-sm">
											<p class="text-muted-foreground">{m.partner_col_payable()}</p>
											{@render statementAmount(statement)}
										</div>
										{#if statement.customers.length > 0}
											<Button
												variant="outline"
												size="sm"
												class="w-full"
												onclick={() => downloadStatementItems(statement)}
											>
												<Download class="mr-2 h-4 w-4" />{m.partner_downloadcsv()}
											</Button>
										{/if}
									</CardContent>
								</Card>
							{/each}
						</div>
					</div>
					<div class="hidden md:block">
						<Table>
							<TableHeader>
								<TableRow>
									<SortableTableHead
										column="period"
										label={m.partner_col_period()}
										sortColumn={statementSortColumn}
										sortDirection={statementSortDirection}
										ontoggle={handleStatementSort}
									/>
									<SortableTableHead
										class="text-right"
										column="amount"
										label={m.partner_col_amount()}
										sortColumn={statementSortColumn}
										sortDirection={statementSortDirection}
										ontoggle={handleStatementSort}
									/>
									<SortableTableHead
										class="text-right"
										column="status"
										label={m.partner_col_status()}
										sortColumn={statementSortColumn}
										sortDirection={statementSortDirection}
										ontoggle={handleStatementSort}
									/>
									<TableHead></TableHead>
								</TableRow>
							</TableHeader>
							<TableBody>
								{#each sortedStatements as s (s.period_start + s.currency)}
									<TableRow>
										<TableCell class="capitalize">{periodLabel(s.period_key)}</TableCell>
										<TableCell class="text-right font-medium">
											{@render statementAmount(s)}
										</TableCell>
										<TableCell class="text-right">
											{@render statementStatus(s)}
										</TableCell>
										<TableCell class="text-right">
											{#if s.customers.length > 0}
												<Button
													variant="ghost"
													size="icon"
													title={m.partner_downloadcsv()}
													onclick={() => downloadStatementItems(s)}
												>
													<Download class="h-4 w-4" />
												</Button>
											{/if}
										</TableCell>
									</TableRow>
								{/each}
							</TableBody>
						</Table>
					</div>
				{/if}
			</CardContent>
		</Card>
	</div>
{:else if load.error}
	<Card>
		<CardContent class="pt-6">
			<LoadError onRetry={() => load.run()} retrying={load.isLoading} />
		</CardContent>
	</Card>
{:else}
	<div class="space-y-6">
		<Card>
			<CardHeader>
				<div class="skeleton-shimmer h-5 w-56 rounded-sm"></div>
				<div class="skeleton-shimmer mt-2 h-4 w-80 max-w-full rounded-sm"></div>
			</CardHeader>
			<CardContent>
				<div class="skeleton-shimmer h-11 w-full rounded-md"></div>
			</CardContent>
		</Card>

		<div class="grid gap-4 @xl:grid-cols-2">
			<StatCardSkeleton />
			<StatCardSkeleton />
		</div>

		<Card>
			<CardHeader>
				<div class="skeleton-shimmer h-5 w-40 rounded-sm"></div>
			</CardHeader>
			<CardContent>
				<div class="space-y-3 py-2">
					<div class="skeleton-shimmer h-4 w-full rounded-sm"></div>
					<div class="skeleton-shimmer h-4 w-full rounded-sm"></div>
					<div class="skeleton-shimmer h-4 w-2/3 rounded-sm"></div>
				</div>
			</CardContent>
		</Card>
	</div>
{/if}
