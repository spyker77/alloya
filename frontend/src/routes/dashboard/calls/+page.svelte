<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';
	import HighlightedSnippet from '$lib/components/calls/highlighted-snippet.svelte';
	import { callDirectionLabel, callSentimentLabel, callStatusLabel } from '$lib/i18n/lookups-dashboard';
	import { onMount } from 'svelte';
	import { goto, replaceState } from '$app/navigation';
	import { activateOnKey } from '$lib/utils';
	import { page } from '$app/state';
	import { cancelCall, hangupCall, listCalls, queueDialRequest } from '$lib/api/generated';
	import type {
		CallSummaryResponse as Call,
		CallStatusEnum,
		CallDirectionEnum,
		SentimentEnum
	} from '$lib/api/generated';
	import { collectPaged } from '$lib/utils/paginate';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { PageHeader } from '$lib/components/ui/page-header';
	import { PhoneInput } from '$lib/components/ui/phone-input';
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
	import { StatCard } from '$lib/components/ui/stat-card';
	import { EmptyState, NoResults } from '$lib/components/ui/empty-state';
	import { MobileSortSelector } from '$lib/components/ui/mobile-sort-selector';
	import { FilterBar } from '$lib/components/ui/filter-bar';
	import {
		Download,
		Phone,
		CircleCheck,
		ChartColumn,
		Clock,
		CreditCard,
		Plus,
		Send,
		Inbox,
		Smile,
		Frown,
		Meh
	} from 'lucide-svelte';
	import {
		blockedDestinationReason,
		downloadCsv,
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
	import {
		STATUS_PRIORITY,
		getStatusBadgeVariant,
		CallStatus,
		CallDirection,
		Sentiment,
		SEARCH_DEBOUNCE_MS
	} from '$lib/constants';
	import { createResource } from '$lib/utils/resource.svelte';
	import { callDetailHref } from '$lib/utils/call-deeplink';

	let { data } = $props();

	// AbortController for cancelling in-flight requests to prevent race conditions
	let abortController: AbortController | null = null;

	// State for calls data — initialized from load function
	let calls: Call[] = $state([]);
	let assistants = $derived(data.assistants);
	let summary = $derived(data.summary);
	const hasCalls = $derived((summary?.total_calls ?? 0) > 0);
	const assistantById = $derived(new Map(assistants.map((a) => [a.id, a])));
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
	let sentimentFilter = $state<string>(page.url.searchParams.get('sentiment') ?? 'all');

	// Sorting state (client-side sort on current page)
	type SortColumn = 'direction' | 'number' | 'date' | 'duration' | 'cost' | 'status' | 'sentiment';
	let sortColumn = $state<SortColumn>('date');
	let sortDirection = $state<SortDirection>('desc');

	const matchLabel = (field: string) => (field === 'transcript' ? m.calls_match_transcript() : m.calls_match_summary());

	function handleSort(column: SortColumn) {
		const result = toggleSort(sortColumn, sortDirection, column, ['date']);
		sortColumn = result.column;
		sortDirection = result.direction;
	}

	// New call form
	let toNumber = $state('');
	let selectedAssistantId = $derived(data.assistants[0]?.id ?? '');
	let phoneError = $state('');

	// Check if any filter is active
	const hasActiveFilters = $derived(
		searchQuery !== '' || statusFilter !== 'all' || directionFilter !== 'all' || sentimentFilter !== 'all'
	);

	function buildFilterParams() {
		return {
			search: searchQuery || undefined,
			status: statusFilter === 'all' ? undefined : (statusFilter as CallStatusEnum),
			direction: directionFilter === 'all' ? undefined : (directionFilter as CallDirectionEnum),
			sentiment: sentimentFilter === 'all' ? undefined : (sentimentFilter as SentimentEnum)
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
		if (sentimentFilter !== 'all') url.searchParams.set('sentiment', sentimentFilter);
		else url.searchParams.delete('sentiment');
		url.searchParams.set('page', String(targetPage));
		url.searchParams.set('page_size', String(pageSize));
		return url.toString();
	}

	// Debounced server-side filter fetch
	let debounceTimer: ReturnType<typeof setTimeout>;

	const listFetch = createResource(
		async () => {
			abortController?.abort();
			abortController = new AbortController();
			const signal = abortController.signal;

			// Shallow URL sync — keeps the search shareable/back-navigable WITHOUT re-running the page
			// load (which would refetch analytics + every assistant and flash the whole page).
			replaceState(updateUrl(currentPage), {});

			const response = await listCalls({
				query: { page: currentPage, page_size: pageSize, ...buildFilterParams() },
				signal,
				throwOnError: true
			});
			if (signal.aborted) return;
			calls = response.items;
			totalCalls = response.total;
			currentPage = response.page;
		},
		{
			onError: (err) => {
				if (err instanceof Error && err.name === 'AbortError') return '';
				return getErrorMessage(err, m.errors_failedtoloadcalls());
			}
		}
	);

	$effect(() => {
		if (listFetch.error) error = listFetch.error;
	});

	async function fetchFiltered(resetPage = true) {
		if (resetPage) currentPage = 1;
		clearTimeout(debounceTimer);
		await listFetch.run();
	}

	function handleSearchInput() {
		clearTimeout(debounceTimer);
		debounceTimer = setTimeout(() => fetchFiltered(), SEARCH_DEBOUNCE_MS);
	}

	function handleFilterChange() {
		fetchFiltered();
	}

	const isRelevanceOrder = $derived(searchQuery !== '' && sortColumn === 'date' && sortDirection === 'desc');
	const headerSortColumn = $derived<SortColumn | null>(isRelevanceOrder ? null : sortColumn);

	// Sorted calls (client-side sort on server-filtered page)
	const sortedCalls = $derived.by(() => {
		const callsArr = calls ?? [];
		if (isRelevanceOrder) return callsArr;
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
				case 'sentiment': {
					// Order positive → neutral → negative; nulls last regardless of direction.
					const rank = { positive: 0, neutral: 1, negative: 2 } as const;
					const aRank = a.sentiment ? rank[a.sentiment] : Infinity;
					const bRank = b.sentiment ? rank[b.sentiment] : Infinity;
					if (aRank === Infinity && bRank !== Infinity) return 1;
					if (bRank === Infinity && aRank !== Infinity) return -1;
					comparison = aRank - bRank;
					break;
				}
			}

			return sortDirection === 'desc' ? -comparison : comparison;
		});
	});

	const exportAction = createResource(
		async () => {
			const allCalls = await collectPaged((p, ps) =>
				listCalls({ query: { page: p, page_size: ps, ...buildFilterParams() }, throwOnError: true })
			);
			if (allCalls.length === 0) return;

			const headers = [
				m.csv_direction(),
				m.csv_callednumber(),
				m.csv_outgoingnumber(),
				m.csv_status(),
				m.csv_sentiment(),
				m.csv_duration(),
				m.csv_cost(),
				m.csv_date()
			];
			const rows = allCalls.map((call) => [
				callDirectionLabel(call.direction),
				call.called_number,
				call.outgoing_number,
				callStatusLabel(call.status),
				call.sentiment ? callSentimentLabel(call.sentiment) : '',
				formatDuration(call.duration ?? 0, 'short'),
				formatNumber(call.billed_cost ?? 0, 2),
				parseUTCDate(call.created_at).toISOString()
			]);

			downloadCsv(`calls-export-${formatDateISO(new Date())}.csv`, headers, rows);
			toast.success(m.toasts_callsexported());
		},
		{
			onError: (err) => {
				if (err instanceof Error && err.name === 'AbortError') return '';
				return err instanceof Error ? err.message : '';
			}
		}
	);

	$effect(() => {
		if (exportAction.error) toast.error(exportAction.error);
	});

	function exportToCsv() {
		void exportAction.run();
	}

	function clearFilters() {
		searchQuery = '';
		statusFilter = 'all';
		directionFilter = 'all';
		sentimentFilter = 'all';
		fetchFiltered();
	}

	async function goToPage(targetPage: number) {
		if (targetPage < 1 || targetPage > totalPages) return;
		currentPage = targetPage;
		await listFetch.run();
	}

	const dialAction = createResource(
		async () => {
			const newCall = await queueDialRequest({
				body: { called_number: toNumber, assistant_id: selectedAssistantId },
				throwOnError: true
			});
			toast.success(m.toasts_callinitiated());
			await goto(`/dashboard/calls/${newCall.call_id}`);
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtoinitiatecall()) }
	);

	$effect(() => {
		if (dialAction.error) toast.error(dialAction.error);
	});

	async function handleNewCall(e: SubmitEvent) {
		e.preventDefault();
		phoneError = '';
		if (!isValidE164(toNumber)) {
			phoneError = m.calls_form_phonenumberinvalid();
			return;
		}
		const blocked = blockedDestinationReason(toNumber);
		if (blocked) {
			phoneError = blocked === 'country' ? m.calls_form_destinationcountry() : m.calls_form_destinationpremium();
			return;
		}
		if (!selectedAssistantId) return;
		await dialAction.run();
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

<DashboardPageMeta title={m.calls_title()} />

<div class="space-y-6">
	<PageHeader title={m.calls_title()} description={m.calls_subtitle()}>
		{#snippet actions()}
			<Button variant="outline" onclick={exportToCsv} disabled={exportAction.isLoading || totalCalls === 0}>
				<Download class="mr-2 h-4 w-4" />
				{m.calls_exportcsv()}{exportAction.isLoading ? '...' : ''}
			</Button>
			<Button onclick={() => (showNewCallForm = !showNewCallForm)}>
				{#if showNewCallForm}
					{m.common_cancel()}
				{:else}
					<Phone class="mr-2 h-4 w-4" />
					{m.calls_newcall()}
				{/if}
			</Button>
		{/snippet}
	</PageHeader>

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
							<PhoneInput
								id="toNumber"
								placeholder={m.common_phone_placeholder()}
								bind:value={toNumber}
								required
								disabled={dialAction.isLoading}
								class={phoneError ? 'border-destructive' : ''}
							/>
							{#if phoneError}
								<p class="text-error-700 text-sm">{phoneError}</p>
							{/if}
						</div>
						<div class="space-y-2">
							<Label for="assistant">{m.calls_table_assistant()} *</Label>
							<Select
								id="assistant"
								bind:value={selectedAssistantId}
								disabled={dialAction.isLoading}
								options={assistants.map((a) => ({ value: a.id, label: a.name }))}
							/>
						</div>
					</div>

					<Button type="submit" disabled={dialAction.isLoading || !selectedAssistantId || !toNumber.trim()}>
						{#if dialAction.isLoading}
							<Spinner />
						{/if}
						{dialAction.isLoading ? m.calls_calling() : m.calls_startcall()}
					</Button>
				</form>
			</CardContent>
		</Card>
	{/if}

	{#if hasCalls}
		<!-- Stats Cards -->
		<div class="grid gap-4 md:grid-cols-5">
			<StatCard title={m.dashboard_totalcalls()} icon={Phone}>
				{#snippet value()}{summary?.total_calls ?? 0}{/snippet}
				{#snippet subtitle()}<p class="text-muted-foreground text-xs">{m.dashboard_alltime()}</p>{/snippet}
			</StatCard>
			<StatCard title={m.calls_filters_completed()} icon={CircleCheck}>
				{#snippet value()}{summary?.completed_calls ?? 0}{/snippet}
				{#snippet subtitle()}<p class="text-muted-foreground text-xs">
						{m.dashboard_error_count({ count: summary?.error_calls ?? 0 })}
					</p>{/snippet}
			</StatCard>
			<StatCard title={m.dashboard_successrate()} icon={ChartColumn}>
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

	{#if hasCalls}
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
					<Label for="sentiment" class="mb-2 block text-sm">{m.calls_table_sentiment()}</Label>
					<Select
						id="sentiment"
						bind:value={sentimentFilter}
						class="h-10"
						onchange={handleFilterChange}
						options={[
							{ value: 'all', label: m.calls_filters_all() },
							...[
								{ value: Sentiment.POSITIVE, label: m.calls_sentiment_positive() },
								{ value: Sentiment.NEUTRAL, label: m.calls_sentiment_neutral() },
								{ value: Sentiment.NEGATIVE, label: m.calls_sentiment_negative() }
							].sort((a, b) => a.label.localeCompare(b.label))
						]}
					/>
				</div>
			{/snippet}
		</FilterBar>
	{/if}

	{#if !hasCalls}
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
	{:else}
		<div class="relative">
			{#if listFetch.isLoading}
				<div class="bg-background/40 absolute inset-0 z-10 flex items-start justify-center rounded-lg pt-12">
					<Spinner />
				</div>
			{/if}
			<div class={listFetch.isLoading ? 'pointer-events-none opacity-50 transition-opacity' : 'transition-opacity'}>
				{#if sortedCalls.length === 0}
					<NoResults
						message={searchQuery ? m.calls_search_noresults({ query: searchQuery }) : undefined}
						onClear={clearFilters}
					/>
				{:else}
					<!-- Mobile card view -->
					<div class="md:hidden">
						<!-- Mobile sort selector -->
						<MobileSortSelector
							options={[
								...(searchQuery
									? [{ column: 'relevance', direction: 'desc' as SortDirection, label: m.calls_sort_relevance() }]
									: []),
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
								{ column: 'status', direction: 'asc', label: m.calls_table_status() + ' ↑' },
								{ column: 'sentiment', direction: 'asc', label: m.calls_table_sentiment() + ' ↑' },
								{ column: 'sentiment', direction: 'desc', label: m.calls_table_sentiment() + ' ↓' }
							]}
							sortColumn={isRelevanceOrder ? 'relevance' : sortColumn}
							{sortDirection}
							onSortChange={(col, dir) => {
								if (col === 'relevance') {
									sortColumn = 'date';
									sortDirection = 'desc';
								} else {
									sortColumn = col as SortColumn;
									sortDirection = dir;
								}
							}}
						/>
						<div class="grid gap-3">
							{#each sortedCalls as call (call.id)}
								{@const assistant = call.assistant_id ? assistantById.get(call.assistant_id) : undefined}
								{@const assistantName = assistant?.name ?? call.assistant_name ?? null}
								<a href={callDetailHref(call)} class="block">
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
																<Avatar
																	id={assistant.id}
																	name={assistant.name}
																	avatarUrl={assistant.avatar_url}
																	size="xs"
																/>
															{/if}
															<span class="truncate">{assistantName}</span>
														</div>
													{/if}
													<div class="text-muted-foreground flex flex-wrap items-center gap-2 text-sm">
														<span>{formatDuration(call.duration)}</span>
														{#if call.billed_cost}<span>• {formatCostMinor(call.billed_cost, call.currency)}</span>{/if}
													</div>
													<p class="text-muted-foreground mt-1 text-xs">{formatDate(call.created_at)}</p>
													{#if call.match?.snippet}
														<p class="mt-1.5 line-clamp-2 text-xs">
															<span class="text-muted-foreground/70 text-[11px]">{matchLabel(call.match.field)}:</span>
															<HighlightedSnippet text={call.match.snippet} />
														</p>
													{/if}
												</div>
												<div class="flex flex-col items-end gap-1">
													<Badge variant={getStatusBadgeVariant(call.status)}>{callStatusLabel(call.status)}</Badge>
													{#if call.sentiment}
														<Badge
															variant={call.sentiment === Sentiment.POSITIVE
																? 'success'
																: call.sentiment === Sentiment.NEGATIVE
																	? 'error'
																	: 'secondary'}
														>
															{#if call.sentiment === Sentiment.POSITIVE}
																<Smile class="mr-1 h-3 w-3" />
															{:else if call.sentiment === Sentiment.NEGATIVE}
																<Frown class="mr-1 h-3 w-3" />
															{:else}
																<Meh class="mr-1 h-3 w-3" />
															{/if}
															{callSentimentLabel(call.sentiment)}
														</Badge>
													{/if}
												</div>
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
											sortColumn={headerSortColumn}
											{sortDirection}
											ontoggle={handleSort}
										/>
										<SortableTableHead
											column="number"
											label={m.calls_table_number()}
											sortColumn={headerSortColumn}
											{sortDirection}
											ontoggle={handleSort}
										/>
										<TableHead>{m.calls_table_assistant()}</TableHead>
										<SortableTableHead
											column="duration"
											label={m.calls_table_duration()}
											sortColumn={headerSortColumn}
											{sortDirection}
											ontoggle={handleSort}
										/>
										<SortableTableHead
											column="cost"
											label={m.calls_details_cost()}
											sortColumn={headerSortColumn}
											{sortDirection}
											ontoggle={handleSort}
										/>
										<SortableTableHead
											column="status"
											label={m.calls_table_status()}
											sortColumn={headerSortColumn}
											{sortDirection}
											ontoggle={handleSort}
										/>
										<SortableTableHead
											column="sentiment"
											label={m.calls_table_sentiment()}
											sortColumn={headerSortColumn}
											{sortDirection}
											ontoggle={handleSort}
										/>
										<SortableTableHead
											column="date"
											label={m.calls_table_created()}
											sortColumn={headerSortColumn}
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
										{@const assistantName = assistant?.name ?? call.assistant_name ?? null}
										<TableRow
											class="table-row-interactive cursor-pointer"
											onclick={() => goto(callDetailHref(call))}
											role="button"
											tabindex={0}
											onkeydown={activateOnKey(() => goto(callDetailHref(call)))}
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
												{#if call.match?.snippet}
													<span class="mt-0.5 block max-w-xs truncate"
														><span class="text-muted-foreground/70 text-[11px]"
															>{matchLabel(call.match.field)}:&nbsp;</span
														><HighlightedSnippet text={call.match.snippet} /></span
													>
												{/if}
											</TableCell>
											<TableCell>
												{#if assistantName}
													<div class="flex items-center gap-2">
														{#if assistant}
															<Avatar
																id={assistant.id}
																name={assistant.name}
																avatarUrl={assistant.avatar_url}
																size="xs"
															/>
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
												{#if call.sentiment}
													<Badge
														variant={call.sentiment === Sentiment.POSITIVE
															? 'success'
															: call.sentiment === Sentiment.NEGATIVE
																? 'error'
																: 'secondary'}
													>
														{#if call.sentiment === Sentiment.POSITIVE}
															<Smile class="mr-1 h-3 w-3" />
														{:else if call.sentiment === Sentiment.NEGATIVE}
															<Frown class="mr-1 h-3 w-3" />
														{:else}
															<Meh class="mr-1 h-3 w-3" />
														{/if}
														{callSentimentLabel(call.sentiment)}
													</Badge>
												{:else}
													<span class="text-muted-foreground text-sm">—</span>
												{/if}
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
					<div class="mt-6">
						<Pagination
							{currentPage}
							{totalPages}
							totalItems={totalCalls}
							{pageSize}
							isLoading={listFetch.isLoading}
							onchange={goToPage}
						/>
					</div>
				{/if}
			</div>
		</div>
	{/if}
</div>
