<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { onMount } from 'svelte';
	import { replaceState } from '$app/navigation';
	import { page } from '$app/state';
	import { listTeams } from '$lib/api/generated';
	import type { TeamResponse } from '$lib/api/generated';
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';
	import PageHeader from '$lib/components/ui/page-header/page-header.svelte';
	import { Button } from '$lib/components/ui/button';
	import { Card, CardContent } from '$lib/components/ui/card';
	import { Avatar } from '$lib/components/ui/avatar';
	import { FilterBar } from '$lib/components/ui/filter-bar';
	import { Pagination } from '$lib/components/ui/pagination';
	import { EmptyState, NoResults } from '$lib/components/ui/empty-state';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Alert } from '$lib/components/ui/alert';
	import { createResource } from '$lib/utils/resource.svelte';
	import { getErrorMessage } from '$lib/utils';
	import { SEARCH_DEBOUNCE_MS } from '$lib/constants';
	import { Plus, UsersRound } from 'lucide-svelte';

	let { data } = $props();
	let abortController: AbortController | null = null;

	let teams: TeamResponse[] = $state([]);
	let currentPage = $state(1);
	let pageSize = $state(20);
	let totalTeams = $state(0);
	let error = $state('');
	$effect.pre(() => {
		teams = data.teams;
		currentPage = data.currentPage;
		pageSize = data.pageSize;
		totalTeams = data.total;
	});

	let searchQuery = $state(page.url.searchParams.get('search') ?? '');
	const hasActiveFilters = $derived(searchQuery !== '');
	const totalPages = $derived(Math.max(1, Math.ceil(totalTeams / pageSize)));

	function updateUrl(targetPage: number) {
		const url = new URL(page.url);
		if (searchQuery) url.searchParams.set('search', searchQuery);
		else url.searchParams.delete('search');
		if (targetPage > 1) url.searchParams.set('page', String(targetPage));
		else url.searchParams.delete('page');
		return url.toString();
	}

	let debounceTimer: ReturnType<typeof setTimeout>;

	const listFetch = createResource(
		async () => {
			abortController?.abort();
			abortController = new AbortController();
			const signal = abortController.signal;

			replaceState(updateUrl(currentPage), {});

			const response = await listTeams({
				query: { page: currentPage, page_size: pageSize, search: searchQuery || undefined },
				signal,
				throwOnError: true
			});
			if (signal.aborted) return;
			teams = response.items;
			totalTeams = response.total;
			currentPage = response.page;
		},
		{
			onError: (err) => {
				if (err instanceof Error && err.name === 'AbortError') return '';
				return getErrorMessage(err, m.errors_failedtoloaddata());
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

	function clearSearch() {
		searchQuery = '';
		fetchFiltered();
	}

	async function goToPage(targetPage: number) {
		if (targetPage < 1 || targetPage > totalPages) return;
		currentPage = targetPage;
		await listFetch.run();
	}

	onMount(() => {
		return () => abortController?.abort();
	});
</script>

<DashboardPageMeta title={m.teams_title()} />

<div class="space-y-6">
	<PageHeader title={m.teams_title()} description={m.teams_subtitle()}>
		{#snippet actions()}
			<Button href="/dashboard/teams/new">
				<Plus class="h-4 w-4" />
				{m.teams_createteam()}
			</Button>
		{/snippet}
	</PageHeader>

	{#if error}
		<Alert variant="error">{error}</Alert>
	{/if}

	{#if totalTeams === 0 && !hasActiveFilters}
		<EmptyState icon={UsersRound} title={m.teams_empty_title()} description={m.teams_empty_description()} />
	{:else}
		<FilterBar
			bind:searchValue={searchQuery}
			searchPlaceholder={m.teams_searchplaceholder()}
			{hasActiveFilters}
			onClear={clearSearch}
			onSearchInput={handleSearchInput}
		/>

		{#if teams.length === 0}
			<NoResults onClear={clearSearch} />
		{:else}
			<div class="relative">
				{#if listFetch.isLoading}
					<div class="bg-background/40 absolute inset-0 z-10 flex items-start justify-center rounded-lg pt-12">
						<Spinner />
					</div>
				{/if}
				<div class={listFetch.isLoading ? 'pointer-events-none opacity-50 transition-opacity' : 'transition-opacity'}>
					<div class="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
						{#each teams as team (team.id)}
							<a href="/dashboard/teams/{team.id}" class="block">
								<Card class="card-interactive h-full">
									<CardContent class="space-y-3 pt-6">
										<div class="flex items-center justify-between gap-2">
											<h3 class="truncate font-medium">{team.name}</h3>
											<span class="text-muted-foreground flex shrink-0 items-center gap-1 text-xs">
												<UsersRound class="h-3.5 w-3.5" />
												{m.teams_memberscount({ count: team.members.length })}
											</span>
										</div>
										{#if team.description}
											<p class="text-muted-foreground line-clamp-2 text-sm">{team.description}</p>
										{/if}
										{#if team.members.length > 0}
											<div class="flex flex-wrap gap-1.5">
												{#each team.members.slice(0, 6) as member (member.id)}
													<Avatar name={member.name} seed={member.id} size="xs" />
												{/each}
											</div>
										{/if}
									</CardContent>
								</Card>
							</a>
						{/each}
					</div>

					<div class="mt-6">
						<Pagination
							{currentPage}
							{totalPages}
							totalItems={totalTeams}
							{pageSize}
							isLoading={listFetch.isLoading}
							onchange={goToPage}
						/>
					</div>
				</div>
			</div>
		{/if}
	{/if}
</div>
