<script lang="ts">
	import * as mShared from '#lib/i18n/messages-shared.js';
	import { buildListUrl } from '#lib/utils/paginate.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import DashboardPageMeta from '#lib/components/DashboardPageMeta.svelte';
	import { goto } from '$app/navigation';
	import { applySortDirection } from '#lib/utils/index.js';
	import { page } from '$app/state';
	import { listCampaigns } from '#lib/api/generated/index.js';
	import type { CampaignResponse as Campaign, CampaignStatusEnum } from '#lib/api/generated/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { PageHeader } from '#lib/components/ui/page-header/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { Card, CardContent } from '#lib/components/ui/card/index.js';
	import {
		Table,
		TableBody,
		TableLinkCell,
		TableHeader,
		TableRow,
		SortableTableHead
	} from '#lib/components/ui/table/index.js';
	import { Pagination } from '#lib/components/ui/pagination/index.js';
	import { StatusBadge } from '#lib/components/ui/status-badge/index.js';
	import { formatDate, parseUTCDate, getErrorMessage, toggleSort, type SortDirection } from '#lib/utils/index.js';
	import { CampaignStatus } from '#lib/constants.js';
	import { EmptyState, NoResults } from '#lib/components/ui/empty-state/index.js';
	import { MobileSortSelector } from '#lib/components/ui/mobile-sort-selector/index.js';
	import { FilterBar } from '#lib/components/ui/filter-bar/index.js';
	import { LoadError } from '#lib/components/ui/load-error/index.js';
	import { createFilteredList } from '#lib/utils/filtered-list.svelte.js';
	import { Plus, Megaphone, ChevronRight } from '@lucide/svelte';

	let { data } = $props();
	let campaigns: Campaign[] = $derived(data.campaigns);
	let assistants = $derived(data.assistants);
	let pageSize = $derived(data.pageSize);

	let searchQuery = $derived(data.search);
	let statusFilter = $derived<string>(data.status ?? 'all');

	const hasSelectedFilters = $derived(statusFilter !== 'all');
	const hasActiveFilters = $derived(searchQuery !== '' || hasSelectedFilters);
	let showFilters = $derived(data.totalCampaigns > 0 || Boolean(data.search || data.status));

	type SortColumn = 'name' | 'assistant' | 'contacts' | 'status' | 'created';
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
		return buildListUrl(page.url, buildFilterParams(), targetPage, pageSize);
	}

	const list = createFilteredList({
		get pageSize() {
			return pageSize;
		},
		serverTotal: () => data.totalCampaigns,
		serverPage: () => data.currentPage,
		load: async (targetPage, signal) => {
			const response = await listCampaigns({
				query: { page: targetPage, page_size: pageSize, ...buildFilterParams() },
				signal,
				throwOnError: true
			});
			if (signal.aborted) return undefined;
			void goto(updateUrl(response.page), { shallow: true, replace: true, reset: false });
			campaigns = response.items;
			showFilters = response.total > 0 || hasActiveFilters;
			return { total: response.total, page: response.page };
		},
		onError: (err) => getErrorMessage(err, m.errors_failedtoloadcampaigns())
	});

	const currentPage = $derived(list.page);
	const totalPages = $derived(list.totalPages);

	const handleSearchInput = () => list.search();
	const handleFilterChange = () => void list.apply();
	const goToPage = (targetPage: number) => list.goTo(targetPage);
	const fetchFiltered = () => void list.apply();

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
					comparison = a.total_contacts - b.total_contacts;
					break;
				case 'status':
					comparison = a.status.localeCompare(b.status);
					break;
				case 'created':
					comparison = parseUTCDate(a.created_at).getTime() - parseUTCDate(b.created_at).getTime();
					break;
			}

			return applySortDirection(comparison, sortDirection);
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

	$effect.pre(() => {
		void data.campaigns;
		return list.dispose;
	});
</script>

<DashboardPageMeta title={m.campaigns_title()} />

<div class="space-y-6">
	<PageHeader title={m.campaigns_title()}>
		{#snippet actions()}
			<Button href="/dashboard/campaigns/new">
				<Plus class="mr-2 h-4 w-4" />
				{m.campaigns_createcampaign()}
			</Button>
		{/snippet}
	</PageHeader>

	{#if showFilters}
		<FilterBar
			bind:searchValue={searchQuery}
			searchPlaceholder={m.campaigns_filters_searchplaceholder()}
			{hasSelectedFilters}
			pending={list.isPending}
			onClear={clearFilters}
			onSearchInput={handleSearchInput}
		>
			{#snippet filters()}
				<div class="w-full sm:w-40">
					<Label for="status" class="mb-2 block text-sm">{m.common_status()}</Label>
					<Select
						id="status"
						bind:value={statusFilter}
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

	{#if list.error}
		<LoadError message={list.error} onRetry={() => list.reload()} retrying={list.isLoading} />
	{:else if !showFilters}
		<EmptyState icon={Megaphone} title={m.campaigns_nocampaigns()} description={m.campaigns_nocampaignsdescription()}>
			{#snippet actions()}
				{#if assistants.length === 0}
					<Button href="/dashboard/assistants/new" size="lg">
						<Plus class="mr-2 h-4 w-4" />
						{m.assistants_hire()}
					</Button>
				{/if}
			{/snippet}
		</EmptyState>
	{:else if sortedCampaigns.length === 0}
		<NoResults />
	{:else}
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
			<div class="grid grid-cols-1 gap-3">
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
										<StatusBadge kind="campaign" status={campaign.status} />
										<ChevronRight class="text-muted-foreground h-5 w-5" />
									</div>
								</div>
							</CardContent>
						</Card>
					</a>
				{/each}
			</div>
		</div>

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
								column="contacts"
								label={m.campaigns_table_contacts()}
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
							{@const href = `/dashboard/campaigns/${campaign.id}`}
							<TableRow class="table-row-interactive">
								<TableLinkCell {href} primary>
									<div>
										<span class="font-medium">{campaign.name}</span>
										{#if campaign.description}
											<p class="text-muted-foreground line-clamp-1 text-xs">{campaign.description}</p>
										{/if}
									</div>
								</TableLinkCell>
								<TableLinkCell {href}>{getAssistantName(campaign.assistant_id)}</TableLinkCell>
								<TableLinkCell {href}>
									<span class="text-muted-foreground">
										{campaign.total_contacts}
									</span>
								</TableLinkCell>
								<TableLinkCell {href}>
									<StatusBadge kind="campaign" status={campaign.status} />
								</TableLinkCell>
								<TableLinkCell {href}>
									<span class="text-muted-foreground text-sm">{formatDate(campaign.created_at)}</span>
								</TableLinkCell>
							</TableRow>
						{/each}
					</TableBody>
				</Table>
			</div>
		</Card>

		<Pagination
			{currentPage}
			{totalPages}
			totalItems={list.total}
			{pageSize}
			isLoading={list.isLoading}
			onchange={goToPage}
		/>
	{/if}
</div>
