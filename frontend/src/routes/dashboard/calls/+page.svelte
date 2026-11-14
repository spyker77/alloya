<script lang="ts">
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import DashboardPageMeta from '#lib/components/DashboardPageMeta.svelte';
	import HighlightedSnippet from '#lib/components/calls/highlighted-snippet.svelte';
	import {
		journalStatus,
		callCostLabel,
		callDirectionLabel,
		callSentimentLabel,
		callStatusLabel
	} from '#lib/i18n/lookups-dashboard.js';
	import { onMount, untrack } from 'svelte';
	import { goto, invalidate } from '$app/navigation';
	import type { Snapshot } from './$types';
	import { navigating, page } from '$app/state';
	import { cancelCall, hangupCall, listCalls, listPhoneNumbers, queueDialRequest } from '#lib/api/generated/index.js';
	import type {
		CallSummaryResponse as Call,
		DialRequest,
		CallStatusEnum,
		CallDirectionEnum,
		SentimentEnum
	} from '#lib/api/generated/index.js';
	import { buildListUrl, collectPaged } from '#lib/utils/paginate.js';
	import { toast } from 'svelte-sonner';
	import { LoadError } from '#lib/components/ui/load-error/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { PageHeader } from '#lib/components/ui/page-header/index.js';
	import { PhoneInput } from '#lib/components/ui/phone-input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { StatusBadge } from '#lib/components/ui/status-badge/index.js';
	import { Avatar } from '#lib/components/ui/avatar/index.js';
	import {
		Table,
		TableBody,
		TableCell,
		TableLinkCell,
		TableHead,
		TableHeader,
		TableRow,
		SortableTableHead
	} from '#lib/components/ui/table/index.js';
	import { Pagination } from '#lib/components/ui/pagination/index.js';
	import { StatCard } from '#lib/components/ui/stat-card/index.js';
	import { EmptyState, NoResults } from '#lib/components/ui/empty-state/index.js';
	import { MobileSortSelector } from '#lib/components/ui/mobile-sort-selector/index.js';
	import { FilterBar } from '#lib/components/ui/filter-bar/index.js';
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
	} from '@lucide/svelte';
	import {
		applySortDirection,
		blockedDestinationReason,
		callCounterparty,
		compareNullableNumbers,
		downloadCsv,
		formatCostMinor,
		formatDate,
		formatDateISO,
		formatDuration,
		formatNumber,
		getErrorMessage,
		isValidE164,
		minorToMajor,
		parseUTCDate,
		toggleSort,
		type SortDirection
	} from '#lib/utils/index.js';
	import { STATUS_PRIORITY, CallStatus, CallDirection, Sentiment, PhoneNumberStatus } from '#lib/constants.js';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { createFilteredList } from '#lib/utils/filtered-list.svelte.js';
	import { callDetailHref, isPlainCallNavigation } from '#lib/utils/call-deeplink.js';

	let { data } = $props();

	const calls: Call[] = $derived(data.calls);
	let assistants = $derived(data.assistants);
	let summary = $derived(data.summary);
	const showJournal = $derived(
		(summary?.total_calls ?? 0) > 0 || Boolean(data.filters.assistant_id || data.callsError)
	);
	const assistantById = $derived(new Map(assistants.map((a) => [a.id, a])));
	let showNewCallForm = $state(false);
	let hangingUpCallId = $state<string | null>(null);
	let cancellingCallId = $state<string | null>(null);

	const pageSize = $derived(data.pageSize);

	const hasActionableCall = $derived(
		calls?.some(
			(c) => c.status === CallStatus.PROCESSING || c.status === CallStatus.SCHEDULED || c.status === CallStatus.QUEUED
		) ?? false
	);

	let searchQuery = $state(untrack(() => data.filters.search ?? ''));
	let assistantFilter = $state(untrack(() => data.filters.assistant_id));
	let statusFilter = $state<string>(untrack(() => data.filters.status ?? 'all'));
	let directionFilter = $state<string>(untrack(() => data.filters.direction ?? 'all'));
	let sentimentFilter = $state<string>(untrack(() => data.filters.sentiment ?? 'all'));
	let filterNavigation: { url: string } | null = null;
	let syncedFilters: typeof data.filters | undefined;
	$effect.pre(() => {
		const filters = data.filters;
		untrack(() => {
			if (syncedFilters === filters) return;
			syncedFilters = filters;
			if (filterNavigation?.url === page.url.href) return;
			searchQuery = filters.search ?? '';
			assistantFilter = filters.assistant_id;
			statusFilter = filters.status ?? 'all';
			directionFilter = filters.direction ?? 'all';
			sentimentFilter = filters.sentiment ?? 'all';
		});
	});

	type SortColumn = 'direction' | 'number' | 'assistant' | 'date' | 'duration' | 'cost' | 'status' | 'sentiment';
	let sortColumn = $state<SortColumn>('date');
	let sortDirection = $state<SortDirection>('desc');
	export const snapshot: Snapshot<{ sortColumn: SortColumn; sortDirection: SortDirection }> = {
		capture: () => ({ sortColumn, sortDirection }),
		restore: (saved) => {
			sortColumn = saved.sortColumn;
			sortDirection = saved.sortDirection;
		}
	};

	function openCall(event: MouseEvent, call: Call) {
		if (!isPlainCallNavigation(event)) return;
		event.preventDefault();
		void navigateToCall(call);
	}

	function navigateToCall(call: Parameters<typeof callDetailHref>[0]) {
		return goto(callDetailHref(call), {
			state: { callsListOrigin: { href: page.url.pathname + page.url.search, callId: call.id } }
		});
	}

	const matchLabel = (field: string) => (field === 'transcript' ? m.calls_match_transcript() : m.calls_match_summary());

	function handleSort(column: SortColumn) {
		const result = toggleSort(sortColumn, sortDirection, column, ['date']);
		sortColumn = result.column;
		sortDirection = result.direction;
	}

	let toNumber = $state('');
	const dialNumbers = createResource(async (signal) => {
		const phones = await collectPaged((page, page_size) =>
			listPhoneNumbers({ query: { page, page_size }, signal, throwOnError: true })
		);
		return phones.filter((phone) => phone.status === PhoneNumberStatus.ACTIVE && phone.supports_outbound);
	});
	let fromNumberId = $state('');
	const selectedNumberId = $derived.by(() => {
		const numbers = dialNumbers.data ?? [];
		if (fromNumberId) return numbers.find((phone) => phone.id === fromNumberId)?.id ?? '';
		return numbers.length === 1 ? numbers[0].id : '';
	});
	const missingNumber = $derived(Boolean(fromNumberId && !selectedNumberId));
	let previousDial: DialRequest | undefined;
	function setDialForm(open: boolean, numberId: string) {
		previousDial = undefined;
		fromNumberId = numberId;
		showNewCallForm = open;
		dialNumbers.reset();
		if (open) void dialNumbers.run();
	}

	let dialAssistantId = $state('');
	const selectedAssistantId = $derived(
		dialAssistantId ? (assistantById.get(dialAssistantId)?.id ?? '') : (assistants[0]?.id ?? '')
	);
	let phoneError = $state('');

	const hasSelectedFilters = $derived(
		Boolean(assistantFilter) || statusFilter !== 'all' || directionFilter !== 'all' || sentimentFilter !== 'all'
	);

	function buildFilterParams() {
		return {
			assistant_id: assistantFilter,
			search: searchQuery || undefined,
			status: statusFilter === 'all' ? undefined : (statusFilter as CallStatusEnum),
			direction: directionFilter === 'all' ? undefined : (directionFilter as CallDirectionEnum),
			sentiment: sentimentFilter === 'all' ? undefined : (sentimentFilter as SentimentEnum)
		};
	}

	function updateUrl(targetPage: number) {
		return buildListUrl(page.url, buildFilterParams(), targetPage, pageSize);
	}

	const list = createFilteredList({
		get pageSize() {
			return pageSize;
		},
		serverTotal: () => data.totalCalls,
		serverPage: () => data.currentPage,
		load: async (targetPage, signal) => {
			const navigation = { url: updateUrl(targetPage) };
			filterNavigation = navigation;
			try {
				await goto(navigation.url, {
					replace: true,
					reset: false,
					state: page.state,
					invalidate: ['alloya:calls']
				});
			} catch (err) {
				if (!signal.aborted) throw err;
			} finally {
				if (filterNavigation === navigation) filterNavigation = null;
			}
			if (signal.aborted) return undefined;
			return { total: data.totalCalls, page: data.currentPage };
		},
		onError: (err) => getErrorMessage(err, m.errors_failedtoloadcalls())
	});

	const currentPage = $derived(list.page);
	const totalPages = $derived(list.totalPages);

	const handleSearchInput = () => list.search();
	const handleFilterChange = () => void list.apply();
	const fetchFiltered = () => void list.apply();

	async function refreshCalls() {
		await invalidate('alloya:calls-metadata');
		await list.reload();
	}

	const isRelevanceOrder = $derived(searchQuery !== '' && sortColumn === 'date' && sortDirection === 'desc');
	const headerSortColumn = $derived<SortColumn | null>(isRelevanceOrder ? null : sortColumn);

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
					comparison = callCounterparty(a).localeCompare(callCounterparty(b));
					break;
				case 'assistant': {
					const aName =
						(a.assistant_id ? assistantById.get(a.assistant_id)?.name : undefined) ?? a.assistant_name ?? '';
					const bName =
						(b.assistant_id ? assistantById.get(b.assistant_id)?.name : undefined) ?? b.assistant_name ?? '';
					comparison = aName.localeCompare(bName);
					break;
				}
				case 'date':
					comparison = a.created_at.localeCompare(b.created_at);
					break;
				case 'duration':
					return compareNullableNumbers(a.duration, b.duration, sortDirection);
				case 'cost':
					return compareNullableNumbers(a.billed_cost, b.billed_cost, sortDirection);
				case 'status':
					comparison = (STATUS_PRIORITY[a.status] || 99) - (STATUS_PRIORITY[b.status] || 99);
					break;
				case 'sentiment': {
					const rank = { positive: 0, neutral: 1, negative: 2 } as const;
					const aRank = a.sentiment ? rank[a.sentiment] : Infinity;
					const bRank = b.sentiment ? rank[b.sentiment] : Infinity;
					if (aRank === Infinity && bRank !== Infinity) return 1;
					if (bRank === Infinity && aRank !== Infinity) return -1;
					comparison = aRank - bRank;
					break;
				}
			}

			return applySortDirection(comparison, sortDirection);
		});
	});

	const exportAction = createResource(
		async () => {
			const filters = data.filters;
			const allCalls = await collectPaged((p, ps) =>
				listCalls({ query: { page: p, page_size: ps, ...filters }, throwOnError: true })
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
				callStatusLabel(journalStatus(call)),
				call.sentiment ? callSentimentLabel(call.sentiment) : '',
				formatDuration(call.duration ?? 0, 'short'),
				typeof call.billed_cost === 'number' ? minorToMajor(call.billed_cost).toFixed(2) : '',
				parseUTCDate(call.created_at).toISOString()
			]);

			downloadCsv(`calls-export-${formatDateISO(new Date())}.csv`, headers, rows);
			toast.success(m.toasts_callsexported());
		},
		{
			onError: (err) => {
				if (err instanceof Error && err.name === 'AbortError') return '';
				return err instanceof Error ? err.message : '';
			},
			toast: true
		}
	);

	function exportToCsv() {
		void exportAction.run();
	}

	function clearFilters() {
		assistantFilter = undefined;
		searchQuery = '';
		statusFilter = 'all';
		directionFilter = 'all';
		sentimentFilter = 'all';
		fetchFiltered();
	}

	const goToPage = (targetPage: number) => list.goTo(targetPage);

	const dialAction = createResource(
		async (signal) => {
			if (
				previousDial?.called_number !== toNumber ||
				previousDial.assistant_id !== selectedAssistantId ||
				previousDial.phone_number_id !== selectedNumberId
			) {
				previousDial = {
					called_number: toNumber,
					assistant_id: selectedAssistantId,
					phone_number_id: selectedNumberId,
					client_reference: crypto.randomUUID()
				};
			}
			const newCall = await queueDialRequest({ body: previousDial, signal, throwOnError: true });
			if (signal.aborted || (navigating.to && navigating.to.url.pathname !== page.url.pathname)) return;
			toast.success(m.toasts_callinitiated());
			await navigateToCall({ id: newCall.call_id });
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtoinitiatecall()), toast: true }
	);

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
		if (!selectedAssistantId || !selectedNumberId || dialNumbers.isLoading || dialAction.isLoading) return;
		await dialAction.run();
	}

	async function handleHangup(callId: string) {
		if (hangingUpCallId) return;
		hangingUpCallId = callId;
		try {
			await hangupCall({ path: { call_id: callId }, throwOnError: true });
			toast.success(m.toasts_callhungup());
			await refreshCalls();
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
			await refreshCalls();
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtocancelcall()));
		} finally {
			cancellingCallId = null;
		}
	}

	onMount(() => {
		const url = new URL(page.url.href);
		const from = url.searchParams.get('from');
		if (from) {
			setDialForm(true, from);
			url.searchParams.delete('from');
			void goto(url, { replace: true, reset: false, state: page.state });
		}
		return () => {
			list.dispose();
			dialNumbers.reset();
			dialAction.reset();
		};
	});
</script>

<DashboardPageMeta title={m.calls_title()} />

<div class="space-y-6">
	<PageHeader title={m.calls_title()}>
		{#snippet descriptionExtra()}
			{#if data.filters.assistant_id}
				{@const name = assistantById.get(data.filters.assistant_id)?.name}
				<p class="text-muted-foreground text-sm wrap-anywhere">
					{name ? `${m.calls_table_assistant()}: ${name}` : m.calls_filters_assistant_calls()}
				</p>
			{/if}
		{/snippet}
		{#snippet actions()}
			<Button onclick={() => setDialForm(!showNewCallForm, '')} disabled={dialAction.isLoading}>
				{#if showNewCallForm}
					{m.common_cancel()}
				{:else}
					<Phone class="h-4 w-4" />
					{m.calls_newcall()}
				{/if}
			</Button>
			<Button variant="outline" onclick={exportToCsv} disabled={exportAction.isLoading || list.total === 0}>
				<Download class="mr-2 h-4 w-4" />
				{m.calls_exportcsv()}{exportAction.isLoading ? '...' : ''}
			</Button>
		{/snippet}
	</PageHeader>

	{#if showNewCallForm}
		<Card>
			<CardHeader>
				<CardTitle>{m.calls_newcall()}</CardTitle>
				<CardDescription>{m.calls_form_phonenumberhelp()}</CardDescription>
			</CardHeader>
			<CardContent>
				<form onsubmit={handleNewCall} class="space-y-4">
					<div class="grid gap-4 @2xl:grid-cols-2">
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
							{#if assistants.length}
								<Select
									id="assistant"
									value={selectedAssistantId}
									onchange={(id) => (dialAssistantId = id)}
									disabled={dialAction.isLoading}
									options={assistants.map((a) => ({ value: a.id, label: a.name }))}
								/>
							{:else}
								<Button variant="outline" href="/dashboard/assistants/new">{m.assistants_hire()}</Button>
							{/if}
						</div>
					</div>

					{#if dialNumbers.error}
						<LoadError
							message={dialNumbers.error}
							onRetry={() => void dialNumbers.run()}
							retrying={dialNumbers.isLoading}
						/>
					{:else if dialNumbers.data?.length}
						{#if dialNumbers.data.length > 1 || missingNumber}
							<div class="space-y-2">
								{#if missingNumber}
									<p class="text-muted-foreground text-sm" role="status">{m.calls_form_from_unavailable()}</p>
								{/if}
								<Label for="fromNumber">{m.calls_form_fromnumber()}</Label>
								<Select
									id="fromNumber"
									value={selectedNumberId}
									onchange={(value) => (fromNumberId = value)}
									placeholder={m.calls_form_fromnumber()}
									disabled={dialAction.isLoading}
									options={dialNumbers.data.map((phone) => ({ value: phone.id, label: phone.phone_number }))}
								/>
							</div>
						{:else}
							<p class="text-muted-foreground text-sm">
								{m.calls_form_fromnumber()} · {dialNumbers.data[0].phone_number}
							</p>
						{/if}
					{:else if dialNumbers.data}
						<p class="text-muted-foreground text-sm">{m.calls_form_nooutbound()}</p>
					{/if}
					<ActionGroup layout="stack">
						<Button
							type="submit"
							disabled={dialAction.isLoading || !selectedAssistantId || !selectedNumberId || !toNumber.trim()}
						>
							{#if dialAction.isLoading}
								<Spinner />
							{/if}
							{dialAction.isLoading ? m.calls_calling() : m.calls_startcall()}
						</Button>
					</ActionGroup>
				</form>
			</CardContent>
		</Card>
	{/if}

	{#if summary && showJournal}
		<div class="grid gap-4 @xl:grid-cols-2 @2xl:grid-cols-3 @4xl:grid-cols-5">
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
			<StatCard title={m.dashboard_completed_share()} icon={ChartColumn}>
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

	{#if showJournal}
		<FilterBar
			bind:searchValue={searchQuery}
			searchPlaceholder={m.calls_filters_searchplaceholder()}
			{hasSelectedFilters}
			pending={list.isPending}
			onClear={clearFilters}
			onSearchInput={handleSearchInput}
		>
			{#snippet filters()}
				<div class="w-full sm:w-40">
					<Label for="direction" class="mb-2 block text-sm">{m.calls_table_direction()}</Label>
					<Select
						id="direction"
						bind:value={directionFilter}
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

	<div aria-busy={list.isLoading}>
		{#if data.callsError || list.error}
			<LoadError message={data.callsError || list.error} onRetry={refreshCalls} retrying={list.isLoading} />
		{:else if !showJournal}
			<EmptyState icon={Phone} title={m.calls_nocalls()} description={m.calls_nocallsdescription()}>
				{#snippet actions()}
					{#if assistants.length === 0}
						<Button href="/dashboard/assistants/new" size="lg">
							<Plus class="mr-2 h-4 w-4" />
							{m.assistants_hire()}
						</Button>
					{/if}
				{/snippet}
			</EmptyState>
		{:else}
			<div inert={list.isPending}>
				{#if sortedCalls.length === 0}
					<NoResults message={searchQuery ? m.calls_search_noresults({ query: searchQuery }) : undefined} />
				{:else}
					<div class="md:hidden">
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
								{ column: 'assistant', direction: 'asc', label: m.calls_table_assistant() + ' ↑' },
								{ column: 'assistant', direction: 'desc', label: m.calls_table_assistant() + ' ↓' },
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
						<div class="grid grid-cols-1 gap-3">
							{#each sortedCalls as call (call.id)}
								{@const assistant = call.assistant_id ? assistantById.get(call.assistant_id) : undefined}
								{@const assistantName = assistant?.name ?? call.assistant_name ?? null}
								<Card class="hover:bg-muted/50 transition-colors">
									<a href={callDetailHref(call)} onclick={(event) => openCall(event, call)} class="block">
										<CardContent class="p-4">
											<div class="flex items-start justify-between gap-3">
												<div class="min-w-0 flex-1">
													<div class="mb-1 flex items-center gap-2">
														{#if call.direction === CallDirection.OUTGOING}
															<Send class="text-success-700 h-4 w-4 shrink-0" />
														{:else}
															<Inbox class="text-info-700 h-4 w-4 shrink-0" />
														{/if}
														<p class="truncate font-medium">{callCounterparty(call)}</p>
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
														{#if typeof call.billed_cost === 'number'}<span
																>• {callCostLabel(call.billed_cost, call.currency)}</span
															>{/if}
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
													<StatusBadge kind="call" status={journalStatus(call)} />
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
									</a>
								</Card>
							{/each}
						</div>
					</div>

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
										<SortableTableHead
											column="assistant"
											label={m.calls_table_assistant()}
											sortColumn={headerSortColumn}
											{sortDirection}
											ontoggle={handleSort}
										/>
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
										{@const link = {
											href: callDetailHref(call),
											onclick: (event: MouseEvent) => openCall(event, call)
										}}
										<TableRow class="table-row-interactive">
											<TableLinkCell {...link}>
												<div class="flex items-center gap-2">
													{#if call.direction === CallDirection.OUTGOING}
														<Send class="text-success-700 h-4 w-4" />
														<span>{m.calls_direction_outgoing()}</span>
													{:else}
														<Inbox class="text-info-700 h-4 w-4" />
														<span>{m.calls_direction_incoming()}</span>
													{/if}
												</div>
											</TableLinkCell>
											<TableLinkCell {...link} primary>
												<span class="font-medium">{callCounterparty(call)}</span>
												{#if call.match?.snippet}
													<span class="mt-0.5 block max-w-xs truncate"
														><span class="text-muted-foreground/70 text-[11px]"
															>{matchLabel(call.match.field)}:&nbsp;</span
														><HighlightedSnippet text={call.match.snippet} /></span
													>
												{/if}
											</TableLinkCell>
											<TableLinkCell {...link}>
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
											</TableLinkCell>
											<TableLinkCell {...link}>{formatDuration(call.duration)}</TableLinkCell>
											<TableLinkCell {...link}>{callCostLabel(call.billed_cost, call.currency)}</TableLinkCell>
											<TableLinkCell {...link}>
												<StatusBadge kind="call" status={journalStatus(call)} />
											</TableLinkCell>
											<TableLinkCell {...link}>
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
											</TableLinkCell>
											<TableLinkCell {...link}>
												<span class="text-muted-foreground text-sm">{formatDate(call.created_at)}</span>
											</TableLinkCell>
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

					<div class="mt-6">
						<Pagination
							{currentPage}
							{totalPages}
							totalItems={list.total}
							{pageSize}
							isLoading={list.isLoading}
							onchange={goToPage}
						/>
					</div>
				{/if}
			</div>
		{/if}
	</div>
</div>
