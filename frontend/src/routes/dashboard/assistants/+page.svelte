<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';
	import { voiceLabel } from '$lib/i18n/lookups-dashboard';
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { getAssistantsAnalytics, listAssistants } from '$lib/api/generated';
	import type {
		AssistantResponse as Assistant,
		AnalyticsAssistantsResponse,
		AnalyticsAssistantItem,
		AssistantLeaderboardEntry
	} from '$lib/api/generated';
	import { Button } from '$lib/components/ui/button';
	import { PageHeader } from '$lib/components/ui/page-header';
	import { Label } from '$lib/components/ui/label';
	import { Select } from '$lib/components/ui/select';
	import { Card, CardContent } from '$lib/components/ui/card';
	import { Badge } from '$lib/components/ui/badge';
	import { Avatar } from '$lib/components/ui/avatar';
	import { Table, TableBody, TableCell, TableHeader, TableRow, SortableTableHead } from '$lib/components/ui/table';
	import { Pagination } from '$lib/components/ui/pagination';
	import { Alert } from '$lib/components/ui/alert';
	import { StatCard, StatCardSkeleton } from '$lib/components/ui/stat-card';
	import { EmptyState, NoResults } from '$lib/components/ui/empty-state';
	import { MobileSortSelector } from '$lib/components/ui/mobile-sort-selector';
	import { FilterBar } from '$lib/components/ui/filter-bar';
	import {
		formatCost,
		formatCostMinor,
		formatDate,
		getErrorMessage,
		parseUTCDate,
		toggleSort,
		type SortDirection
	} from '$lib/utils';
	import { VOICES, SEARCH_DEBOUNCE_MS } from '$lib/constants';
	import { createResource } from '$lib/utils/resource.svelte';
	import { removedAssistantIds } from '$lib/stores/optimistic.svelte';
	import {
		Plus,
		Trophy,
		Clock,
		CreditCard,
		Activity,
		TriangleAlert,
		User,
		Mic,
		Globe,
		MessageSquare
	} from 'lucide-svelte';

	let { data } = $props();

	let assistants: Assistant[] = $state([]);
	let error = $state('');
	// Hide optimistically-removed assistants from the leaderboard highlights too, not just the list.
	let leaderboard = $derived.by(() => {
		const lb = data.leaderboard;
		if (!lb) return lb;
		const keep = (e: AssistantLeaderboardEntry | null | undefined): AssistantLeaderboardEntry | null =>
			e && removedAssistantIds.has(e.assistant_id) ? null : (e ?? null);
		return {
			...lb,
			top_performer: keep(lb.top_performer),
			fastest_resolver: keep(lb.fastest_resolver),
			most_cost_effective: keep(lb.most_cost_effective),
			busiest: keep(lb.busiest),
			needs_attention: keep(lb.needs_attention)
		};
	});
	let leaderboardLoading = $state(false);
	let assistantsAnalytics = $state<AnalyticsAssistantsResponse | null>(null);
	$effect.pre(() => {
		assistants = data.assistants;
		assistantsAnalytics = data.assistantsAnalytics;
	});

	// AbortController for cancelling in-flight requests to prevent race conditions
	let abortController: AbortController | null = null;

	// Build a lookup map from assistant_id -> analytics item
	const analyticsMap = $derived(
		new Map<string, AnalyticsAssistantItem>((assistantsAnalytics?.items ?? []).map((item) => [item.assistant_id, item]))
	);

	// Helper to get analytics for an assistant
	function getStats(assistantId: string): AnalyticsAssistantItem | undefined {
		return analyticsMap.get(assistantId);
	}

	const assistantById = $derived(new Map(assistants.map((a) => [a.id, a])));

	// Pagination state
	let currentPage = $state(1);
	let pageSize = $state(20);
	let totalAssistants = $state(0);
	$effect.pre(() => {
		currentPage = data.currentPage;
		totalAssistants = data.totalAssistants;
	});

	// Filter state — initialized from URL params
	let searchQuery = $state(page.url.searchParams.get('search') ?? '');
	let voiceFilter = $state<string>(page.url.searchParams.get('voice') ?? 'all');

	// Sorting state (client-side sort on current page)
	type SortColumn = 'name' | 'voice' | 'calls' | 'cost' | 'created';
	let sortColumn = $state<SortColumn>('created');
	let sortDirection = $state<SortDirection>('desc');

	function handleSort(column: SortColumn) {
		const result = toggleSort(sortColumn, sortDirection, column, ['created', 'calls', 'cost']);
		sortColumn = result.column;
		sortDirection = result.direction;
	}

	// Sorted assistants (client-side sort on server-filtered page)
	const sortedAssistants = $derived.by(() => {
		const assistantsArr = (assistants ?? []).filter((a) => !removedAssistantIds.has(a.id));
		if (!sortColumn) return assistantsArr;

		return [...assistantsArr].sort((a, b) => {
			let comparison = 0;

			switch (sortColumn) {
				case 'name':
					comparison = a.name.localeCompare(b.name);
					break;
				case 'voice':
					comparison = a.voice.localeCompare(b.voice);
					break;
				case 'calls':
					comparison = (getStats(a.id)?.total_calls ?? 0) - (getStats(b.id)?.total_calls ?? 0);
					break;
				case 'cost':
					comparison = (getStats(a.id)?.total_cost ?? 0) - (getStats(b.id)?.total_cost ?? 0);
					break;
				case 'created':
					comparison = parseUTCDate(a.created_at).getTime() - parseUTCDate(b.created_at).getTime();
					break;
			}

			return sortDirection === 'desc' ? -comparison : comparison;
		});
	});

	// Computed pagination values
	const totalPages = $derived(Math.ceil(totalAssistants / pageSize) || 1);

	// Check if any filter is active
	const hasActiveFilters = $derived(searchQuery !== '' || voiceFilter !== 'all');

	// Debounced server-side filter fetch
	let debounceTimer: ReturnType<typeof setTimeout>;

	function buildFilterParams() {
		return {
			search: searchQuery || undefined,
			voice: voiceFilter === 'all' ? undefined : voiceFilter
		};
	}

	function updateUrl(targetPage: number) {
		const url = new URL(page.url);
		if (searchQuery) url.searchParams.set('search', searchQuery);
		else url.searchParams.delete('search');
		if (voiceFilter !== 'all') url.searchParams.set('voice', voiceFilter);
		else url.searchParams.delete('voice');
		url.searchParams.set('page', String(targetPage));
		url.searchParams.set('page_size', String(pageSize));
		return url.toString();
	}

	const listFetch = createResource(
		async () => {
			abortController?.abort();
			abortController = new AbortController();
			const signal = abortController.signal;

			await goto(updateUrl(currentPage), { replaceState: true, noScroll: true });

			const [response, analytics] = await Promise.all([
				listAssistants({
					query: { page: currentPage, page_size: pageSize, ...buildFilterParams() },
					signal,
					throwOnError: true
				}),
				getAssistantsAnalytics({ throwOnError: true })
			]);
			if (signal.aborted) return;
			assistants = response.items;
			totalAssistants = response.total;
			currentPage = response.page;
			assistantsAnalytics = analytics;
			// Drop optimistic removals only once both the list and the leaderboard no longer reference them.
			for (const rid of removedAssistantIds) {
				const inLeaderboard = [
					data.leaderboard?.top_performer,
					data.leaderboard?.fastest_resolver,
					data.leaderboard?.most_cost_effective,
					data.leaderboard?.busiest,
					data.leaderboard?.needs_attention
				].some((e) => e?.assistant_id === rid);
				if (!response.items.some((i) => i.id === rid) && !inLeaderboard) removedAssistantIds.delete(rid);
			}
		},
		{
			onError: (err) => {
				if (err instanceof Error && err.name === 'AbortError') return '';
				return getErrorMessage(err, m.errors_failedtoloadassistants());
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

	function clearFilters() {
		searchQuery = '';
		voiceFilter = 'all';
		fetchFiltered();
	}

	async function goToPage(targetPage: number) {
		if (targetPage < 1 || targetPage > totalPages) return;
		currentPage = targetPage;
		await listFetch.run();
	}

	onMount(() => {
		// Cleanup: cancel any in-flight requests when component unmounts
		return () => {
			abortController?.abort();
		};
	});
</script>

<DashboardPageMeta title={m.assistants_title()} />

<div class="space-y-6">
	<PageHeader title={m.assistants_title()} description={m.assistants_subtitle()}>
		{#snippet actions()}
			<Button href="/dashboard/assistants/new">
				<Plus class="mr-2 h-4 w-4" />
				{m.assistants_newassistant()}
			</Button>
		{/snippet}
	</PageHeader>

	{#if error}
		<Alert variant="error">{error}</Alert>
	{/if}

	{#snippet leaderboardLink(entry: AssistantLeaderboardEntry)}
		{@const a = assistantById.get(entry.assistant_id)}
		<a
			href="/dashboard/assistants/{entry.assistant_id}"
			class="text-muted-foreground hover:text-primary flex items-center gap-1.5 truncate text-xs transition-colors"
		>
			<Avatar
				id={entry.assistant_id}
				name={a?.name ?? entry.assistant_name}
				avatarUrl={a?.avatar_url}
				size="xs"
				class="h-4 w-4 ring-0 ring-offset-0"
			/>
			<span class="truncate">{entry.assistant_name}</span>
		</a>
	{/snippet}

	{#if !listFetch.isLoading && assistants.length > 0}
		<!-- Performance Stats -->
		{#if leaderboardLoading}
			<div class="grid gap-4 md:grid-cols-5">
				{#each Array.from({ length: 5 }) as _, i (i)}
					<StatCardSkeleton />
				{/each}
			</div>
		{:else}
			<div class="grid gap-4 md:grid-cols-5">
				<!-- Top Performer -->
				<StatCard title={m.assistants_leaderboard_topperformer()} icon={Trophy}>
					{#snippet value()}
						{#if leaderboard?.top_performer}
							{leaderboard.top_performer.formatted_value}
						{:else}
							-
						{/if}
					{/snippet}
					{#snippet subtitle()}
						{#if leaderboard?.top_performer}
							{@render leaderboardLink(leaderboard.top_performer)}
						{:else}
							<p class="text-muted-foreground text-xs">{m.assistants_leaderboard_nodata()}</p>
						{/if}
					{/snippet}
				</StatCard>

				<!-- Fastest Resolver -->
				<StatCard title={m.assistants_leaderboard_fastestresolver()} icon={Clock}>
					{#snippet value()}
						{#if leaderboard?.fastest_resolver}
							{leaderboard.fastest_resolver.formatted_value}
						{:else}
							-
						{/if}
					{/snippet}
					{#snippet subtitle()}
						{#if leaderboard?.fastest_resolver}
							{@render leaderboardLink(leaderboard.fastest_resolver)}
						{:else}
							<p class="text-muted-foreground text-xs">{m.assistants_leaderboard_nodata()}</p>
						{/if}
					{/snippet}
				</StatCard>

				<!-- Most Cost-Effective -->
				<StatCard title={m.assistants_leaderboard_mostcosteffective()} icon={CreditCard}>
					{#snippet value()}
						{#if leaderboard?.most_cost_effective}
							{leaderboard.most_cost_effective.formatted_value}
						{:else}
							-
						{/if}
					{/snippet}
					{#snippet subtitle()}
						{#if leaderboard?.most_cost_effective}
							{@render leaderboardLink(leaderboard.most_cost_effective)}
						{:else}
							<p class="text-muted-foreground text-xs">{m.assistants_leaderboard_nodata()}</p>
						{/if}
					{/snippet}
				</StatCard>

				<!-- Most Active -->
				<StatCard title={m.assistants_leaderboard_busiest()} icon={Activity}>
					{#snippet value()}
						{#if leaderboard?.busiest}
							{leaderboard.busiest.formatted_value}
						{:else}
							-
						{/if}
					{/snippet}
					{#snippet subtitle()}
						{#if leaderboard?.busiest}
							{@render leaderboardLink(leaderboard.busiest)}
						{:else}
							<p class="text-muted-foreground text-xs">{m.assistants_leaderboard_nodata()}</p>
						{/if}
					{/snippet}
				</StatCard>

				<!-- Needs Attention -->
				<StatCard title={m.assistants_leaderboard_needsattention()} icon={TriangleAlert}>
					{#snippet value()}
						{#if leaderboard?.needs_attention}
							{leaderboard.needs_attention.formatted_value}
						{:else}
							&#10003;
						{/if}
					{/snippet}
					{#snippet subtitle()}
						{#if leaderboard?.needs_attention}
							{@render leaderboardLink(leaderboard.needs_attention)}
						{:else}
							<p class="text-muted-foreground text-xs">{m.common_all()}</p>
						{/if}
					{/snippet}
				</StatCard>
			</div>
		{/if}
	{/if}

	{#if !listFetch.isLoading || hasActiveFilters}
		<!-- Filters -->
		<FilterBar
			bind:searchValue={searchQuery}
			searchPlaceholder={m.assistants_filters_searchplaceholder()}
			{hasActiveFilters}
			onClear={clearFilters}
			onSearchInput={handleSearchInput}
		>
			{#snippet filters()}
				<div class="w-full sm:w-36">
					<Label for="voice" class="mb-2 block text-sm">{m.assistants_form_voice()}</Label>
					<Select
						id="voice"
						bind:value={voiceFilter}
						class="h-10"
						onchange={handleFilterChange}
						options={[
							{ value: 'all', label: m.calls_filters_all() },
							...VOICES.map((v) => ({ value: v, label: voiceLabel(v) }))
						]}
					/>
				</div>
			{/snippet}
		</FilterBar>
	{/if}

	{#if listFetch.isLoading}
		<!-- Skeleton Loading State -->
		<div class="grid gap-4 md:grid-cols-3">
			{#each Array.from({ length: 3 }) as _, i (i)}
				<Card>
					<CardContent class="pt-6">
						<div class="skeleton-shimmer mb-1 h-8 w-16 rounded-sm"></div>
						<div class="skeleton-shimmer h-4 w-24 rounded-sm"></div>
					</CardContent>
				</Card>
			{/each}
		</div>
		<Card>
			<CardContent class="p-6">
				<div class="skeleton-shimmer mb-4 h-10 w-full rounded-sm"></div>
			</CardContent>
		</Card>
		<Card>
			<div class="p-6">
				<div class="space-y-4">
					{#each Array.from({ length: 5 }) as _, i (i)}
						<div class="bg-muted/30 flex items-center justify-between rounded-xl p-4">
							<div class="flex items-center gap-4">
								<div class="skeleton-shimmer h-5 w-32 rounded-sm"></div>
								<div class="skeleton-shimmer h-5 w-16 rounded-full"></div>
								<div class="skeleton-shimmer h-5 w-12 rounded-full"></div>
							</div>
							<div class="skeleton-shimmer h-8 w-16 rounded-sm"></div>
						</div>
					{/each}
				</div>
			</div>
		</Card>
	{:else if assistants.length === 0}
		<EmptyState icon={User} title={m.assistants_noassistants()} description={m.assistants_noassistantsdescription()}>
			<!-- Feature highlights -->
			<div class="mx-auto mt-6 grid max-w-sm gap-3 text-left">
				<div class="bg-muted/50 flex items-start gap-3 rounded-xl p-3">
					<div class="bg-primary/10 text-primary flex h-8 w-8 shrink-0 items-center justify-center rounded-lg">
						<Mic class="h-4 w-4" />
					</div>
					<div>
						<p class="text-sm font-medium">{m.assistants_features_customvoice()}</p>
						<p class="text-muted-foreground text-xs">{m.assistants_features_customvoicedesc()}</p>
					</div>
				</div>
				<div class="bg-muted/50 flex items-start gap-3 rounded-xl p-3">
					<div class="bg-primary/10 text-primary flex h-8 w-8 shrink-0 items-center justify-center rounded-lg">
						<Globe class="h-4 w-4" />
					</div>
					<div>
						<p class="text-sm font-medium">{m.assistants_features_smartconversations()}</p>
						<p class="text-muted-foreground text-xs">{m.assistants_features_smartconversationsdesc()}</p>
					</div>
				</div>
				<div class="bg-muted/50 flex items-start gap-3 rounded-xl p-3">
					<div class="bg-primary/10 text-primary flex h-8 w-8 shrink-0 items-center justify-center rounded-lg">
						<MessageSquare class="h-4 w-4" />
					</div>
					<div>
						<p class="text-sm font-medium">{m.assistants_features_callanalytics()}</p>
						<p class="text-muted-foreground text-xs">{m.assistants_features_callanalyticsdesc()}</p>
					</div>
				</div>
			</div>
			<!-- Header always shows "{m.assistants_newassistant()}" — the empty
			     state intentionally omits a duplicate CTA. -->
		</EmptyState>
	{:else if sortedAssistants.length === 0}
		<NoResults onClear={clearFilters} />
	{:else}
		<!-- Mobile card view -->
		<div class="md:hidden">
			<MobileSortSelector
				options={[
					{ column: 'created', direction: 'desc', label: `${m.assistants_table_created()} \u2193` },
					{ column: 'created', direction: 'asc', label: `${m.assistants_table_created()} \u2191` },
					{ column: 'name', direction: 'asc', label: `${m.assistants_table_name()} \u2191` },
					{ column: 'name', direction: 'desc', label: `${m.assistants_table_name()} \u2193` },
					{ column: 'calls', direction: 'desc', label: `${m.assistants_table_calls()} \u2193` },
					{ column: 'calls', direction: 'asc', label: `${m.assistants_table_calls()} \u2191` },
					{ column: 'cost', direction: 'desc', label: `${m.assistants_table_cost()} \u2193` },
					{ column: 'cost', direction: 'asc', label: `${m.assistants_table_cost()} \u2191` },
					{ column: 'voice', direction: 'asc', label: `${m.assistants_table_voice()} \u2191` },
					{ column: 'voice', direction: 'desc', label: `${m.assistants_table_voice()} \u2193` }
				]}
				{sortColumn}
				{sortDirection}
				onSortChange={(col, dir) => {
					sortColumn = col as SortColumn;
					sortDirection = dir;
				}}
			/>
			<div class="grid gap-3">
				{#each sortedAssistants as assistant (assistant.id)}
					<a href="/dashboard/assistants/{assistant.id}" class="block">
						<Card class="hover:bg-muted/50 transition-colors">
							<CardContent class="p-4">
								<div class="flex items-start justify-between gap-3">
									<Avatar id={assistant.id} name={assistant.name} avatarUrl={assistant.avatar_url} size="md" />
									<div class="min-w-0 flex-1">
										<p class="truncate font-medium">{assistant.name}</p>
										{#if assistant.description}
											<p class="text-muted-foreground mt-1 line-clamp-2 text-sm">{assistant.description}</p>
										{/if}
										<div class="mt-3 flex flex-wrap items-center gap-2">
											<Badge variant="secondary">{voiceLabel(assistant.voice)}</Badge>
											{#if getStats(assistant.id)}
												{@const stats = getStats(assistant.id)!}
												<span class="text-muted-foreground text-xs">
													{m.common_calls_count({ count: stats.total_calls })}
													· {formatCostMinor(stats.total_cost, stats.currency)}
												</span>
											{/if}
										</div>
										<p class="text-muted-foreground mt-2 text-xs">
											{formatDate(assistant.created_at)}
										</p>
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
								label={m.assistants_table_name()}
								{sortColumn}
								{sortDirection}
								ontoggle={handleSort}
							/>
							<SortableTableHead
								column="voice"
								label={m.assistants_table_voice()}
								{sortColumn}
								{sortDirection}
								ontoggle={handleSort}
							/>
							<SortableTableHead
								column="calls"
								label={m.assistants_table_calls()}
								{sortColumn}
								{sortDirection}
								ontoggle={handleSort}
							/>
							<SortableTableHead
								column="cost"
								label={m.assistants_table_cost()}
								{sortColumn}
								{sortDirection}
								ontoggle={handleSort}
							/>
							<SortableTableHead
								column="created"
								label={m.assistants_table_created()}
								{sortColumn}
								{sortDirection}
								ontoggle={handleSort}
							/>
						</TableRow>
					</TableHeader>
					<TableBody>
						{#each sortedAssistants as assistant (assistant.id)}
							<tr
								class="table-row-interactive cursor-pointer border-b"
								onclick={() => goto(`/dashboard/assistants/${assistant.id}`)}
								role="button"
								tabindex="0"
								onkeydown={(e) => e.key === 'Enter' && goto(`/dashboard/assistants/${assistant.id}`)}
							>
								<TableCell>
									<div class="flex items-center gap-3">
										<Avatar id={assistant.id} name={assistant.name} avatarUrl={assistant.avatar_url} size="sm" />
										<span class="font-medium">{assistant.name}</span>
									</div>
								</TableCell>
								<TableCell>
									<Badge variant="secondary">{voiceLabel(assistant.voice)}</Badge>
								</TableCell>
								<TableCell>
									<span class="text-sm">{getStats(assistant.id)?.total_calls ?? 0}</span>
								</TableCell>
								<TableCell>
									<span class="text-sm"
										>{formatCost(getStats(assistant.id)?.total_cost, getStats(assistant.id)?.currency)}</span
									>
								</TableCell>
								<TableCell>
									<span class="text-muted-foreground text-sm">{formatDate(assistant.created_at)}</span>
								</TableCell>
							</tr>
						{/each}
					</TableBody>
				</Table>
			</div>
		</Card>

		<Pagination
			{currentPage}
			{totalPages}
			totalItems={totalAssistants}
			{pageSize}
			isLoading={listFetch.isLoading}
			onchange={goToPage}
		/>
	{/if}
</div>
