<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { onMount } from 'svelte';
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';
	import { campaignStatusLabel } from '$lib/i18n/lookups-dashboard';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { listCampaigns } from '$lib/api/generated';
	import type { CampaignResponse as Campaign, CampaignStatusEnum } from '$lib/api/generated';
	import { Button } from '$lib/components/ui/button';
	import { Label } from '$lib/components/ui/label';
	import { Select } from '$lib/components/ui/select';
	import { Card, CardContent } from '$lib/components/ui/card';
	import { Badge } from '$lib/components/ui/badge';
	import { Table, TableBody, TableCell, TableHeader, TableRow, SortableTableHead } from '$lib/components/ui/table';
	import { Pagination } from '$lib/components/ui/pagination';
	import { formatDate, parseUTCDate, getErrorMessage, toggleSort, type SortDirection } from '$lib/utils';
	import { getStatusBadgeVariant, CampaignStatus, SEARCH_DEBOUNCE_MS } from '$lib/constants';
	import { EmptyState, NoResults } from '$lib/components/ui/empty-state';
	import { MobileSortSelector } from '$lib/components/ui/mobile-sort-selector';
	import { FilterBar } from '$lib/components/ui/filter-bar';
	import { Alert } from '$lib/components/ui/alert';
	import { createResource } from '$lib/utils/resource.svelte';
	import { Plus, Megaphone, ChevronRight } from 'lucide-svelte';

	let { data } = $props();
	let abortController: AbortController | null = null;
	let campaigns: Campaign[] = $state([]);
	let assistants = $derived(data.assistants);
	let error = $state('');
	let currentPage = $state(1);
	let pageSize = $state(20);
	let totalCampaigns = $state(0);
	$effect.pre(() => {
		campaigns = data.campaigns;
		currentPage = data.currentPage;
		totalCampaigns = data.totalCampaigns;
	});
	const totalPages = $derived(Math.ceil(totalCampaigns / pageSize) || 1);

	// Filter state — initialized from URL params
	let searchQuery = $state(page.url.searchParams.get('search') ?? '');
	let statusFilter = $state<string>(page.url.searchParams.get('status') ?? 'all');

	const hasActiveFilters = $derived(searchQuery !== '' || statusFilter !== 'all');

	// Sorting state (client-side sort on current server page)
	type SortColumn = 'name' | 'assistant' | 'contacts' | 'progress' | 'status' | 'created';
	let sortColumn = $state<SortColumn>('created');
	let sortDirection = $state<SortDirection>('desc');

	function handleSort(column: SortColumn) {
		const result = toggleSort(sortColumn, sortDirection, column, ['created']);
		sortColumn = result.column;
		sortDirection = result.direction;
	}

	const assistantNameMap = $derived(new Map(assistants.map((a) => [a.id, a.name])));

	function buildFilterParams() {
		return {
			search: searchQuery || undefined,
			status: statusFilter === 'all' ? undefined : (statusFilter as CampaignStatusEnum)
		};
	}

	function updateUrl(targetPage: number) {
		const url = new URL(page.url);
		if (searchQuery) url.searchParams.set('search', searchQuery);
		else url.searchParams.delete('search');
		if (statusFilter !== 'all') url.searchParams.set('status', statusFilter);
		else url.searchParams.delete('status');
		url.searchParams.set('page', String(targetPage));
		url.searchParams.set('page_size', String(pageSize));
		return url.toString();
	}

	let debounceTimer: ReturnType<typeof setTimeout>;

	const listFetch = createResource(
		async () => {
			abortController?.abort();
			abortController = new AbortController();
			const signal = abortController.signal;

			await goto(updateUrl(currentPage), { replaceState: true, noScroll: true });

			const response = await listCampaigns({
				query: { page: currentPage, page_size: pageSize, ...buildFilterParams() },
				signal,
				throwOnError: true
			});
			if (signal.aborted) return;
			campaigns = response.items;
			totalCampaigns = response.total;
			currentPage = response.page;
		},
		{
			onError: (err) => {
				if (err instanceof Error && err.name === 'AbortError') return '';
				return getErrorMessage(err, m.errors_failedtoloadcampaigns());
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

	async function goToPage(targetPage: number) {
		if (targetPage < 1 || targetPage > totalPages) return;
		currentPage = targetPage;
		await listFetch.run();
	}

	// Sorted campaigns (client-side sort on server-filtered page)
	const sortedCampaigns = $derived.by(() => {
		if (!sortColumn) return campaigns;

		return [...campaigns].sort((a, b) => {
			let comparison = 0;

			switch (sortColumn) {
				case 'name':
					comparison = a.name.localeCompare(b.name);
					break;
				case 'assistant':
					comparison = getAssistantName(a.assistant_id).localeCompare(getAssistantName(b.assistant_id));
					break;
				case 'contacts':
				case 'progress':
					comparison = a.total_contacts - b.total_contacts;
					break;
				case 'status':
					comparison = a.status.localeCompare(b.status);
					break;
				case 'created':
					comparison = parseUTCDate(a.created_at).getTime() - parseUTCDate(b.created_at).getTime();
					break;
			}

			return sortDirection === 'desc' ? -comparison : comparison;
		});
	});

	function clearFilters() {
		searchQuery = '';
		statusFilter = 'all';
		fetchFiltered();
	}

	function getAssistantName(assistantId: string): string {
		return assistantNameMap.get(assistantId) || m.common_default();
	}

	onMount(() => {
		return () => abortController?.abort();
	});
</script>

<DashboardPageMeta title={m.campaigns_title()} />

<div class="space-y-6">
	<!-- Header -->
	<div class="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
		<div>
			<h1 class="text-3xl font-bold tracking-tight text-balance">{m.campaigns_title()}</h1>
			<p class="text-muted-foreground text-pretty">{m.campaigns_subtitle()}</p>
		</div>
		<Button href="/dashboard/campaigns/new">
			<Plus class="mr-2 h-4 w-4" />
			{m.campaigns_newcampaign()}
		</Button>
	</div>

	{#if error}
		<Alert variant="error">{error}</Alert>
	{/if}

	{#if totalCampaigns > 0 || hasActiveFilters}
		<!-- Filters -->
		<FilterBar
			bind:searchValue={searchQuery}
			searchPlaceholder={m.campaigns_filters_searchplaceholder()}
			{hasActiveFilters}
			clearLabel={m.common_clearfilters()}
			onClear={clearFilters}
			onSearchInput={handleSearchInput}
		>
			{#snippet filters()}
				<div class="w-full sm:w-40">
					<Label for="status" class="mb-2 block text-sm">{m.common_status()}</Label>
					<Select
						id="status"
						bind:value={statusFilter}
						class="h-10"
						onchange={handleFilterChange}
						options={[
							{ value: 'all', label: m.calls_filters_all() },
							{ value: CampaignStatus.COMPLETED, label: m.campaigns_status_completed() },
							{ value: CampaignStatus.DRAFT, label: m.campaigns_status_draft() },
							{ value: CampaignStatus.PAUSED, label: m.campaigns_status_paused() },
							{ value: CampaignStatus.RUNNING, label: m.campaigns_status_running() },
							{ value: CampaignStatus.SCHEDULED, label: m.campaigns_status_scheduled() },
							{ value: CampaignStatus.STOPPED, label: m.campaigns_status_stopped() }
						]}
					/>
				</div>
			{/snippet}
		</FilterBar>
	{/if}

	{#if totalCampaigns === 0 && !hasActiveFilters}
		<!-- The header above shows "{m.campaigns_newcampaign()}" unconditionally,
		     so the empty state only adds a CTA for the prerequisite case (no
		     assistants yet) — otherwise we'd duplicate the header button. -->
		<EmptyState icon={Megaphone} title={m.campaigns_nocampaigns()} description={m.campaigns_nocampaignsdescription()}>
			{#snippet actions()}
				{#if assistants.length === 0}
					<Button href="/dashboard/assistants/new" size="lg">
						<Plus class="mr-2 h-4 w-4" />
						{m.dashboard_createfirstassistant()}
					</Button>
				{/if}
			{/snippet}
		</EmptyState>
	{:else if sortedCampaigns.length === 0}
		<NoResults onClear={clearFilters} clearLabel={m.common_clearfilters()} />
	{:else}
		<!-- Mobile card view -->
		<div class="md:hidden">
			<MobileSortSelector
				options={[
					{ column: 'created', direction: 'desc', label: `${m.campaigns_table_created()} \u2193` },
					{ column: 'created', direction: 'asc', label: `${m.campaigns_table_created()} \u2191` },
					{ column: 'name', direction: 'asc', label: `${m.campaigns_table_name()} \u2191` },
					{ column: 'name', direction: 'desc', label: `${m.campaigns_table_name()} \u2193` },
					{ column: 'status', direction: 'asc', label: `${m.campaigns_table_status()} \u2191` },
					{ column: 'status', direction: 'desc', label: `${m.campaigns_table_status()} \u2193` },
					{ column: 'contacts', direction: 'desc', label: `${m.campaigns_table_contacts()} \u2193` },
					{ column: 'contacts', direction: 'asc', label: `${m.campaigns_table_contacts()} \u2191` }
				]}
				{sortColumn}
				{sortDirection}
				onSortChange={(col, dir) => {
					sortColumn = col as SortColumn;
					sortDirection = dir;
				}}
			/>
			<div class="grid gap-3">
				{#each sortedCampaigns as campaign (campaign.id)}
					<a href="/dashboard/campaigns/{campaign.id}" class="block">
						<Card class="hover:bg-muted/50 transition-colors">
							<CardContent class="p-4">
								<div class="flex items-start justify-between gap-3">
									<div class="min-w-0 flex-1">
										<p class="truncate font-medium">{campaign.name}</p>
										{#if campaign.description}
											<p class="text-muted-foreground mt-1 line-clamp-2 text-sm">{campaign.description}</p>
										{/if}
										<div class="text-muted-foreground mt-2 flex flex-wrap items-center gap-2 text-sm">
											<span>{getAssistantName(campaign.assistant_id)}</span>
											<span>•</span>
											<span>{m.campaigns_table_contacts_count({ count: campaign.total_contacts })}</span>
										</div>
										<p class="text-muted-foreground mt-1 text-xs">
											{formatDate(campaign.created_at)}
										</p>
									</div>
									<div class="flex flex-col items-end gap-2">
										<Badge variant={getStatusBadgeVariant(campaign.status)}>
											{campaignStatusLabel(campaign.status)}
										</Badge>
										<ChevronRight class="text-muted-foreground h-5 w-5" />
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
								column="name"
								label={m.campaigns_table_name()}
								{sortColumn}
								{sortDirection}
								ontoggle={handleSort}
							/>
							<SortableTableHead
								column="assistant"
								label={m.campaigns_table_assistant()}
								{sortColumn}
								{sortDirection}
								ontoggle={handleSort}
							/>
							<SortableTableHead
								column="progress"
								label={m.campaigns_table_progress()}
								{sortColumn}
								{sortDirection}
								ontoggle={handleSort}
							/>
							<SortableTableHead
								column="status"
								label={m.campaigns_table_status()}
								{sortColumn}
								{sortDirection}
								ontoggle={handleSort}
							/>
							<SortableTableHead
								column="created"
								label={m.campaigns_table_created()}
								{sortColumn}
								{sortDirection}
								ontoggle={handleSort}
							/>
						</TableRow>
					</TableHeader>
					<TableBody>
						{#each sortedCampaigns as campaign (campaign.id)}
							<tr
								class="table-row-interactive cursor-pointer border-b"
								onclick={() => goto(`/dashboard/campaigns/${campaign.id}`)}
								role="button"
								tabindex="0"
								onkeydown={(e) => e.key === 'Enter' && goto(`/dashboard/campaigns/${campaign.id}`)}
							>
								<TableCell>
									<div>
										<span class="font-medium">{campaign.name}</span>
										{#if campaign.description}
											<p class="text-muted-foreground line-clamp-1 text-xs">{campaign.description}</p>
										{/if}
									</div>
								</TableCell>
								<TableCell>{getAssistantName(campaign.assistant_id)}</TableCell>
								<TableCell>
									<span class="text-muted-foreground">
										{campaign.total_contacts}
									</span>
								</TableCell>
								<TableCell>
									<Badge variant={getStatusBadgeVariant(campaign.status)}>
										{campaignStatusLabel(campaign.status)}
									</Badge>
								</TableCell>
								<TableCell>
									<span class="text-muted-foreground text-sm">{formatDate(campaign.created_at)}</span>
								</TableCell>
							</tr>
						{/each}
					</TableBody>
				</Table>
			</div>
		</Card>

		<!-- Pagination -->
		<Pagination
			{currentPage}
			{totalPages}
			totalItems={totalCampaigns}
			{pageSize}
			isLoading={listFetch.isLoading}
			onchange={goToPage}
		/>
	{/if}
</div>
