<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { callStatusLabel } from '$lib/i18n/lookups.js';
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { cancelCall, hangupCall, listCalls, queueDialRequest } from '$lib/api/generated';
	import type { CallResponse as Call, CallStatusEnum, CallDirectionEnum } from '$lib/api/generated';
	import { collectPaged } from '$lib/utils/paginate';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Select } from '$lib/components/ui/select';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Badge } from '$lib/components/ui/badge';
	import { Avatar } from '$lib/components/ui/avatar';
	import {
		Table,
		TableBody,
		TableCell,
		TableHead,
		TableHeader,
		TableRow,
		SortableTableHead
	} from '$lib/components/ui/table';
	import { Pagination } from '$lib/components/ui/pagination';
	import { Alert } from '$lib/components/ui/alert';
	import { StatCard, StatCardSkeleton } from '$lib/components/ui/stat-card';
	import { EmptyState, NoResults } from '$lib/components/ui/empty-state';
	import { MobileSortSelector } from '$lib/components/ui/mobile-sort-selector';
	import { FilterBar } from '$lib/components/ui/filter-bar';
	import { Download, Phone, CircleCheck, BarChart3, Clock, CreditCard, Plus, Send, Inbox } from 'lucide-svelte';
	import {
		buildCsv,
		downloadBlob,
		formatCostMinor,
		formatDate,
		formatDateISO,
		formatDuration,
		formatNumber,
		getErrorMessage,
		isValidE164,
		parseUTCDate,
		toggleSort,
		type SortDirection
	} from '$lib/utils';
	import { STATUS_PRIORITY, getStatusBadgeVariant, CallStatus, CallDirection } from '$lib/constants';

	let { data } = $props();

	// AbortController for cancelling in-flight requests to prevent race conditions
	let abortController: AbortController | null = null;

	// State for calls data — initialized from load function
	let calls: Call[] = $state([]);
	let assistants = $derived(data.assistants);
	let summary = $derived(data.summary);
	// Lookup table so the per-row avatar can pull identity (role + custom
	// image) for the assistant who handled the call. Calls only carry
	// ``assistant_id`` + ``assistant_config.name``, so we enrich from the
	// list that's already loaded on this page.
	const assistantById = $derived(new Map(assistants.map((a) => [a.id, a])));
	let isLoading = $state(false);
	let isExporting = $state(false);
	let error = $state('');
	let showNewCallForm = $state(false);
	let hangingUpCallId = $state<string | null>(null);
	let cancellingCallId = $state<string | null>(null);

	// Pagination state
	let currentPage = $state(1);
	let pageSize = $state(20);
	let totalCalls = $state(0);
	$effect.pre(() => {
		calls = data.calls;
		currentPage = data.currentPage;
		totalCalls = data.totalCalls;
	});
	const totalPages = $derived(Math.ceil(totalCalls / pageSize) || 1);

	// Check if any call has actionable status (processing, scheduled, or queued)
	const hasActionableCall = $derived(
		calls?.some(
			(c) => c.status === CallStatus.PROCESSING || c.status === CallStatus.SCHEDULED || c.status === CallStatus.QUEUED
		) ?? false
	);

	// Filter state — initialized from URL params
	let searchQuery = $state(page.url.searchParams.get('search') ?? '');
	let statusFilter = $state<string>(page.url.searchParams.get('status') ?? 'all');
	let directionFilter = $state<string>(page.url.searchParams.get('direction') ?? 'all');

	// Sorting state (client-side sort on current page)
	type SortColumn = 'direction' | 'number' | 'date' | 'duration' | 'cost' | 'status';
	let sortColumn = $state<SortColumn>('date');
	let sortDirection = $state<SortDirection>('desc');

	function handleSort(column: SortColumn) {
		const result = toggleSort(sortColumn, sortDirection, column, ['date']);
		sortColumn = result.column;
		sortDirection = result.direction;
	}

	// New call form
	let toNumber = $state('');
	let selectedAssistantId = $state('');
	$effect.pre(() => void (selectedAssistantId = data.assistants[0]?.id ?? ''));
	let isDialing = $state(false);
	let phoneError = $state('');

	// Check if any filter is active
	const hasActiveFilters = $derived(searchQuery !== '' || statusFilter !== 'all' || directionFilter !== 'all');

	// Build filter params for API calls. The status/direction strings are
	// constrained to their enum values by the UI controls (Select options),
	// so we assert them as the SDK enum types rather than loose strings.
	function buildFilterParams() {
		return {
			search: searchQuery || undefined,
			status: statusFilter === 'all' ? undefined : (statusFilter as CallStatusEnum),
			direction: directionFilter === 'all' ? undefined : (directionFilter as CallDirectionEnum)
		};
	}

	function updateUrl(targetPage: number) {
		const url = new URL(page.url);
		if (searchQuery) url.searchParams.set('search', searchQuery);
		else url.searchParams.delete('search');
		if (statusFilter !== 'all') url.searchParams.set('status', statusFilter);
		else url.searchParams.delete('status');
		if (directionFilter !== 'all') url.searchParams.set('direction', directionFilter);
		else url.searchParams.delete('direction');
		url.searchParams.set('page', String(targetPage));
		url.searchParams.set('page_size', String(pageSize));
		return url.toString();
	}

	// Debounced server-side filter fetch
	let debounceTimer: ReturnType<typeof setTimeout>;

	async function fetchFiltered(resetPage = true) {
		if (resetPage) currentPage = 1;
		clearTimeout(debounceTimer);

		// Cancel any in-flight request
		abortController?.abort();
		abortController = new AbortController();

		isLoading = true;
		await goto(updateUrl(currentPage), { replaceState: true, noScroll: true });

		try {
			const response = await listCalls({
				query: { page: currentPage, page_size: pageSize, ...buildFilterParams() },
				signal: abortController.signal,
				throwOnError: true
			});
			calls = response.items;
			totalCalls = response.total;
			currentPage = response.page;
		} catch (err) {
			if (err instanceof Error && err.name === 'AbortError') return;
			error = getErrorMessage(err, m.errors_failedtoloadcalls());
		} finally {
			isLoading = false;
		}
	}

	function handleSearchInput() {
		clearTimeout(debounceTimer);
		debounceTimer = setTimeout(() => fetchFiltered(), 300);
	}

	function handleFilterChange() {
		fetchFiltered();
	}

	// Sorted calls (client-side sort on server-filtered page)
	const sortedCalls = $derived.by(() => {
		const callsArr = calls ?? [];
		if (!sortColumn) return callsArr;

		return [...callsArr].sort((a, b) => {
			let comparison = 0;

			switch (sortColumn) {
				case 'direction':
					comparison = a.direction.localeCompare(b.direction);
					break;
				case 'number':
					comparison = a.called_number.localeCompare(b.called_number);
					break;
				case 'date':
					comparison = a.created_at.localeCompare(b.created_at);
					break;
				case 'duration': {
					const aDur = a.duration ?? -Infinity;
					const bDur = b.duration ?? -Infinity;
					if (aDur === -Infinity && bDur !== -Infinity) return 1;
					if (bDur === -Infinity && aDur !== -Infinity) return -1;
					comparison = aDur - bDur;
					break;
				}
				case 'cost': {
					const aCost = a.billed_cost ?? -Infinity;
					const bCost = b.billed_cost ?? -Infinity;
					if (aCost === -Infinity && bCost !== -Infinity) return 1;
					if (bCost === -Infinity && aCost !== -Infinity) return -1;
					comparison = aCost - bCost;
					break;
				}
				case 'status':
					comparison = (STATUS_PRIORITY[a.status] || 99) - (STATUS_PRIORITY[b.status] || 99);
					break;
			}

			return sortDirection === 'desc' ? -comparison : comparison;
		});
	});

	async function exportToCsv() {
		isExporting = true;
		try {
			const allCalls = await collectPaged((p, ps) =>
				listCalls({ query: { page: p, page_size: ps, ...buildFilterParams() }, throwOnError: true })
			);
			if (allCalls.length === 0) return;

			const headers = [
				m.csv_direction(),
				m.csv_callednumber(),
				m.csv_outgoingnumber(),
				m.csv_status(),
				m.csv_duration(),
				m.csv_cost(),
				m.csv_date()
			];
			const rows = allCalls.map((call) => [
				call.direction,
				call.called_number,
				call.outgoing_number,
				call.status,
				call.duration?.toString() || '0',
				call.billed_cost?.toFixed(2) || '0.00',
				parseUTCDate(call.created_at).toISOString()
			]);

			const csvContent = buildCsv(headers, rows);

			const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
			downloadBlob(blob, `calls-export-${formatDateISO(new Date())}.csv`);
			toast.success(m.toasts_callsexported());
		} catch (err) {
			if (err instanceof Error && err.name !== 'AbortError') {
				toast.error(err.message);
			}
		} finally {
			isExporting = false;
		}
	}

	function clearFilters() {
		searchQuery = '';
		statusFilter = 'all';
		directionFilter = 'all';
		fetchFiltered();
	}

	// Navigate to a specific page
	async function goToPage(targetPage: number) {
		if (targetPage < 1 || targetPage > totalPages) return;

		// Cancel any in-flight request to prevent race conditions
		abortController?.abort();
		abortController = new AbortController();

		isLoading = true;
		await goto(updateUrl(targetPage), { replaceState: true, noScroll: true });

		try {
			const response = await listCalls({
				query: { page: targetPage, page_size: pageSize, ...buildFilterParams() },
				signal: abortController.signal,
				throwOnError: true
			});
			calls = response.items;
			totalCalls = response.total;
			currentPage = response.page;
		} catch (err) {
			if (err instanceof Error && err.name === 'AbortError') return;
			error = getErrorMessage(err, m.errors_failedtoloadcalls());
		} finally {
			isLoading = false;
		}
	}

	async function handleNewCall(e: SubmitEvent) {
		e.preventDefault();
		phoneError = '';

		// Validate phone number format
		if (!isValidE164(toNumber)) {
			phoneError = m.calls_form_phonenumberinvalid();
			return;
		}

		if (!selectedAssistantId) return;

		isDialing = true;

		try {
			const newCall = await queueDialRequest({
				body: { called_number: toNumber, assistant_id: selectedAssistantId },
				throwOnError: true
			});
			toast.success(m.toasts_callinitiated());
			// Redirect to call details to monitor progress
			await goto(`/dashboard/calls/${newCall.call_id}`);
		} catch (err) {
			const errorMessage = getErrorMessage(err, m.errors_failedtoinitiatecall());
			toast.error(errorMessage);
			isDialing = false;
		}
	}

	async function handleHangup(callId: string) {
		if (hangingUpCallId) return;
		hangingUpCallId = callId;
		try {
			await hangupCall({ path: { call_id: callId }, throwOnError: true });
			toast.success(m.toasts_callhungup());
			// Refresh the call list - backend has already updated the database
			const response = await listCalls({
				query: { page: currentPage, page_size: pageSize, ...buildFilterParams() },
				throwOnError: true
			});
			calls = response.items;
			totalCalls = response.total;
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtohangup()));
		} finally {
			hangingUpCallId = null;
		}
	}

	async function handleCancel(callId: string) {
		if (cancellingCallId) return;
		cancellingCallId = callId;
		try {
			await cancelCall({ path: { call_id: callId }, throwOnError: true });
			toast.success(m.toasts_callcancelled());
			// Refresh the call list - backend has already updated the database
			const response = await listCalls({
				query: { page: currentPage, page_size: pageSize, ...buildFilterParams() },
				throwOnError: true
			});
			calls = response.items;
			totalCalls = response.total;
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtocancelcall()));
		} finally {
			cancellingCallId = null;
		}
	}

	onMount(() => {
		// Cleanup: cancel any in-flight requests when component unmounts
		return () => {
			abortController?.abort();
		};
	});
</script>

<div class="space-y-6">
	<!-- Header -->
	<div class="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
		<div>
			<h1 class="text-3xl font-bold tracking-tight text-balance">{m.calls_title()}</h1>
			<p class="text-muted-foreground text-pretty">{m.calls_subtitle()}</p>
		</div>
		<div class="flex items-center gap-2">
			<Button variant="outline" onclick={exportToCsv} disabled={isExporting || totalCalls === 0}>
				<Download class="mr-2 h-4 w-4" />
				{m.calls_exportcsv()}{isExporting ? '...' : ''}
			</Button>
			<Button onclick={() => (showNewCallForm = !showNewCallForm)}>
				{#if showNewCallForm}
					{m.common_cancel()}
				{:else}
					<Phone class="mr-2 h-4 w-4" />
					{m.calls_newcall()}
				{/if}
			</Button>
		</div>
	</div>

	{#if error}
		<Alert variant="error">{error}</Alert>
	{/if}

	{#if showNewCallForm}
		<Card>
			<CardHeader>
				<CardTitle>{m.calls_newcall()}</CardTitle>
				<CardDescription>{m.calls_form_phonenumberhelp()}</CardDescription>
			</CardHeader>
			<CardContent>
				<form onsubmit={handleNewCall} class="space-y-4">
					<div class="grid gap-4 md:grid-cols-2">
						<div class="space-y-2">
							<Label for="toNumber">{m.calls_form_phonenumber()} *</Label>
							<Input
								id="toNumber"
								type="tel"
								placeholder={m.calls_form_phonenumberplaceholder()}
								bind:value={toNumber}
								required
								disabled={isDialing}
								class={phoneError ? 'border-destructive' : ''}
							/>
							{#if phoneError}
								<p class="text-destructive text-sm">{phoneError}</p>
							{/if}
						</div>
						<div class="space-y-2">
							<Label for="assistant">{m.calls_table_assistant()} *</Label>
							<Select
								id="assistant"
								bind:value={selectedAssistantId}
								disabled={isDialing}
								options={assistants.map((a) => ({ value: a.id, label: a.name }))}
							/>
						</div>
					</div>

					<Button type="submit" disabled={isDialing || !selectedAssistantId || !toNumber.trim()}>
						{#if isDialing}
							<Spinner />
						{/if}
						{isDialing ? m.calls_calling() : m.calls_startcall()}
					</Button>
				</form>
			</CardContent>
		</Card>
	{/if}

	{#if !isLoading && calls.length > 0}
		<!-- Stats Cards -->
		<div class="grid gap-4 md:grid-cols-5">
			<StatCard title={m.dashboard_totalcalls()} icon={Phone}>
				{#snippet value()}{summary?.total_calls ?? 0}{/snippet}
				{#snippet subtitle()}<p class="text-muted-foreground text-xs">{m.dashboard_alltime()}</p>{/snippet}
			</StatCard>
			<StatCard title={m.calls_filters_completed()} icon={CircleCheck}>
				{#snippet value()}{summary?.completed_calls ?? 0}{/snippet}
				{#snippet subtitle()}<p class="text-muted-foreground text-xs">
						{m.dashboard_errorCount({ count: summary?.error_calls ?? 0 })}
					</p>{/snippet}
			</StatCard>
			<StatCard title={m.dashboard_successrate()} icon={BarChart3}>
				{#snippet value()}{formatNumber(summary?.success_rate ?? 0, 1)}%{/snippet}
				{#snippet subtitle()}<p class="text-muted-foreground text-xs">{m.dashboard_alltime()}</p>{/snippet}
			</StatCard>
			<StatCard title={m.calls_table_duration()} icon={Clock}>
				{#snippet value()}{formatDuration(summary?.avg_duration ?? 0)}{/snippet}
				{#snippet subtitle()}<p class="text-muted-foreground text-xs">
						{m.calls_stats_avgpercall()}
					</p>{/snippet}
			</StatCard>
			<StatCard title={m.calls_details_cost()} icon={CreditCard}>
				{#snippet value()}{formatCostMinor(summary?.total_cost, summary?.currency)}{/snippet}
				{#snippet subtitle()}<p class="text-muted-foreground text-xs">{m.common_total()}</p>{/snippet}
			</StatCard>
		</div>
	{/if}

	{#if !isLoading || hasActiveFilters}
		<!-- Filters -->
		<FilterBar
			bind:searchValue={searchQuery}
			searchPlaceholder={m.calls_filters_searchplaceholder()}
			{hasActiveFilters}
			onClear={clearFilters}
			onSearchInput={handleSearchInput}
		>
			{#snippet filters()}
				<div class="w-full sm:w-40">
					<Label for="status" class="mb-2 block text-sm">{m.calls_table_status()}</Label>
					<Select
						id="status"
						bind:value={statusFilter}
						class="h-10"
						onchange={handleFilterChange}
						options={[
							{ value: 'all', label: m.calls_filters_all() },
							...[
								{ value: CallStatus.CANCELLED, label: m.calls_status_cancelled() },
								{ value: CallStatus.COMPLETED, label: m.calls_status_completed() },
								{ value: CallStatus.ERROR, label: m.calls_status_error() },
								{ value: CallStatus.PROCESSING, label: m.calls_status_processing() },
								{ value: CallStatus.QUEUED, label: m.calls_status_queued() },
								{ value: CallStatus.SCHEDULED, label: m.calls_status_scheduled() }
							].sort((a, b) => a.label.localeCompare(b.label))
						]}
					/>
				</div>
				<div class="w-full sm:w-40">
					<Label for="direction" class="mb-2 block text-sm">{m.calls_table_direction()}</Label>
					<Select
						id="direction"
						bind:value={directionFilter}
						class="h-10"
						onchange={handleFilterChange}
						options={[
							{ value: 'all', label: m.calls_filters_all() },
							...[
								{ value: CallDirection.INCOMING, label: m.calls_direction_incoming() },
								{ value: CallDirection.OUTGOING, label: m.calls_direction_outgoing() }
							].sort((a, b) => a.label.localeCompare(b.label))
						]}
					/>
				</div>
			{/snippet}
		</FilterBar>
	{/if}

	{#if isLoading}
		<!-- Skeleton Loading State -->
		<div class="grid gap-4 md:grid-cols-5">
			{#each Array(5) as _, i (i)}
				<StatCardSkeleton />
			{/each}
		</div>
		<Card>
			<CardContent class="p-6">
				<div class="skeleton-shimmer mb-4 h-10 w-full rounded"></div>
			</CardContent>
		</Card>
		<Card>
			<div class="p-6">
				<div class="space-y-4">
					{#each Array(5) as _, i (i)}
						<div class="flex items-center justify-between rounded-lg border p-4">
							<div class="flex items-center gap-4">
								<div class="skeleton-shimmer h-4 w-4 rounded"></div>
								<div class="skeleton-shimmer h-5 w-28 rounded"></div>
								<div class="skeleton-shimmer h-5 w-16 rounded"></div>
								<div class="skeleton-shimmer h-5 w-12 rounded"></div>
							</div>
							<div class="flex items-center gap-4">
								<div class="skeleton-shimmer h-5 w-16 rounded-full"></div>
								<div class="skeleton-shimmer h-8 w-16 rounded"></div>
							</div>
						</div>
					{/each}
				</div>
			</div>
		</Card>
	{:else if calls.length === 0}
		<!-- The header above already exposes "{m.calls_newcall()}" — only show
		     a CTA in the empty state for the prerequisite case (no assistants),
		     otherwise the user has two identical paths to the same form. -->
		<EmptyState icon={Phone} title={m.calls_nocalls()} description={m.calls_nocallsdescription()}>
			{#snippet actions()}
				{#if assistants.length === 0}
					<Button href="/dashboard/assistants/new" size="lg">
						<Plus class="mr-2 h-4 w-4" />
						{m.dashboard_createfirstassistant()}
					</Button>
				{/if}
			{/snippet}
		</EmptyState>
	{:else if sortedCalls.length === 0}
		<NoResults onClear={clearFilters} />
	{:else}
		<!-- Mobile card view -->
		<div class="md:hidden">
			<!-- Mobile sort selector -->
			<MobileSortSelector
				options={[
					{ column: 'date', direction: 'desc', label: m.calls_table_created() + ' ↓' },
					{ column: 'date', direction: 'asc', label: m.calls_table_created() + ' ↑' },
					{ column: 'direction', direction: 'asc', label: m.calls_table_direction() + ' ↑' },
					{ column: 'direction', direction: 'desc', label: m.calls_table_direction() + ' ↓' },
					{ column: 'number', direction: 'asc', label: m.calls_table_number() + ' ↑' },
					{ column: 'number', direction: 'desc', label: m.calls_table_number() + ' ↓' },
					{ column: 'duration', direction: 'desc', label: m.calls_table_duration() + ' ↓' },
					{ column: 'duration', direction: 'asc', label: m.calls_table_duration() + ' ↑' },
					{ column: 'cost', direction: 'desc', label: m.calls_details_cost() + ' ↓' },
					{ column: 'cost', direction: 'asc', label: m.calls_details_cost() + ' ↑' },
					{ column: 'status', direction: 'desc', label: m.calls_table_status() + ' ↓' },
					{ column: 'status', direction: 'asc', label: m.calls_table_status() + ' ↑' }
				]}
				{sortColumn}
				{sortDirection}
				onSortChange={(col, dir) => {
					sortColumn = col as SortColumn;
					sortDirection = dir;
				}}
			/>
			<div class="grid gap-3">
				{#each sortedCalls as call (call.id)}
					{@const assistant = call.assistant_id ? assistantById.get(call.assistant_id) : undefined}
					{@const assistantName = assistant?.name ?? call.assistant_config?.name ?? null}
					<a href="/dashboard/calls/{call.id}" class="block">
						<Card class="hover:bg-muted/50 transition-colors">
							<CardContent class="p-4">
								<div class="flex items-start justify-between gap-3">
									<div class="min-w-0 flex-1">
										<div class="mb-1 flex items-center gap-2">
											{#if call.direction === CallDirection.OUTGOING}
												<Send class="text-success h-4 w-4 shrink-0" />
											{:else}
												<Inbox class="text-info h-4 w-4 shrink-0" />
											{/if}
											<p class="truncate font-medium">{call.called_number}</p>
										</div>
										{#if assistantName}
											<div class="text-muted-foreground mb-1 flex items-center gap-2 text-sm">
												{#if assistant}
													<Avatar id={assistant.id} name={assistant.name} avatarUrl={assistant.avatar_url} size="xs" />
												{/if}
												<span class="truncate">{assistantName}</span>
											</div>
										{/if}
										<div class="text-muted-foreground flex flex-wrap items-center gap-2 text-sm">
											<span>{formatDuration(call.duration)}</span>
											{#if call.billed_cost}<span>• {formatCostMinor(call.billed_cost, call.currency)}</span>{/if}
										</div>
										<p class="text-muted-foreground mt-1 text-xs">{formatDate(call.created_at)}</p>
									</div>
									<Badge variant={getStatusBadgeVariant(call.status)}>{callStatusLabel(call.status)}</Badge>
								</div>
							</CardContent>
						</Card>
					</a>
				{/each}
			</div>
		</div>

		<!-- Desktop table view -->
		<Card class="hidden md:block">
			<div class="overflow-x-auto">
				<Table>
					<TableHeader>
						<TableRow>
							<SortableTableHead
								column="direction"
								label={m.calls_table_direction()}
								{sortColumn}
								{sortDirection}
								ontoggle={handleSort}
							/>
							<SortableTableHead
								column="number"
								label={m.calls_table_number()}
								{sortColumn}
								{sortDirection}
								ontoggle={handleSort}
							/>
							<TableHead>{m.calls_table_assistant()}</TableHead>
							<SortableTableHead
								column="duration"
								label={m.calls_table_duration()}
								{sortColumn}
								{sortDirection}
								ontoggle={handleSort}
							/>
							<SortableTableHead
								column="cost"
								label={m.calls_details_cost()}
								{sortColumn}
								{sortDirection}
								ontoggle={handleSort}
							/>
							<SortableTableHead
								column="status"
								label={m.calls_table_status()}
								{sortColumn}
								{sortDirection}
								ontoggle={handleSort}
							/>
							<SortableTableHead
								column="date"
								label={m.calls_table_created()}
								{sortColumn}
								{sortDirection}
								ontoggle={handleSort}
							/>
							{#if hasActionableCall}
								<TableHead class="text-right">{m.assistants_table_actions()}</TableHead>
							{/if}
						</TableRow>
					</TableHeader>
					<TableBody>
						{#each sortedCalls as call (call.id)}
							{@const assistant = call.assistant_id ? assistantById.get(call.assistant_id) : undefined}
							{@const assistantName = assistant?.name ?? call.assistant_config?.name ?? null}
							<TableRow
								class="table-row-interactive cursor-pointer"
								onclick={() => goto(`/dashboard/calls/${call.id}`)}
								role="button"
								tabindex={0}
								onkeydown={(e) => e.key === 'Enter' && goto(`/dashboard/calls/${call.id}`)}
							>
								<TableCell>
									<div class="flex items-center gap-2">
										{#if call.direction === CallDirection.OUTGOING}
											<Send class="text-success h-4 w-4" />
											<span>{m.calls_direction_outgoing()}</span>
										{:else}
											<Inbox class="text-info h-4 w-4" />
											<span>{m.calls_direction_incoming()}</span>
										{/if}
									</div>
								</TableCell>
								<TableCell>
									<span class="font-medium">{call.called_number}</span>
								</TableCell>
								<TableCell>
									{#if assistantName}
										<div class="flex items-center gap-2">
											{#if assistant}
												<Avatar id={assistant.id} name={assistant.name} avatarUrl={assistant.avatar_url} size="xs" />
											{/if}
											<span class="truncate text-sm">{assistantName}</span>
										</div>
									{:else}
										<span class="text-muted-foreground text-sm">—</span>
									{/if}
								</TableCell>
								<TableCell>{formatDuration(call.duration)}</TableCell>
								<TableCell>{call.billed_cost ? formatCostMinor(call.billed_cost, call.currency) : '-'}</TableCell>
								<TableCell>
									<Badge variant={getStatusBadgeVariant(call.status)}>{callStatusLabel(call.status)}</Badge>
								</TableCell>
								<TableCell>
									<span class="text-muted-foreground text-sm">{formatDate(call.created_at)}</span>
								</TableCell>
								{#if hasActionableCall}
									<TableCell class="text-right">
										{#if call.status === CallStatus.PROCESSING}
											<Button
												variant="destructive"
												size="sm"
												onclick={(e: MouseEvent) => {
													e.stopPropagation();
													handleHangup(call.id);
												}}
												disabled={hangingUpCallId === call.id}
											>
												{#if hangingUpCallId === call.id}
													<Spinner size="sm" class="mr-1" />
													{m.calls_details_hangingup()}
												{:else}
													{m.calls_details_hangup()}
												{/if}
											</Button>
										{:else if call.status === CallStatus.SCHEDULED || call.status === CallStatus.QUEUED}
											<Button
												variant="destructive"
												size="sm"
												onclick={(e: MouseEvent) => {
													e.stopPropagation();
													handleCancel(call.id);
												}}
												disabled={cancellingCallId === call.id}
											>
												{#if cancellingCallId === call.id}
													<Spinner size="sm" class="mr-1" />
													{m.calls_details_cancelling()}
												{:else}
													{m.calls_details_cancelcall()}
												{/if}
											</Button>
										{/if}
									</TableCell>
								{/if}
							</TableRow>
						{/each}
					</TableBody>
				</Table>
			</div>
		</Card>

		<!-- Pagination Controls -->
		<Pagination {currentPage} {totalPages} totalItems={totalCalls} {pageSize} {isLoading} onchange={goToPage} />
	{/if}
</div>
