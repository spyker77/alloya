<script lang="ts">
	import * as mShared from '#lib/i18n/messages-shared.js';
	import { DEFAULT_PAGE_SIZE, buildListUrl } from '#lib/utils/paginate.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { listTeams } from '#lib/api/generated/index.js';
	import type { TeamResponse } from '#lib/api/generated/index.js';
	import DashboardPageMeta from '#lib/components/DashboardPageMeta.svelte';
	import PageHeader from '#lib/components/ui/page-header/page-header.svelte';
	import { LoadError } from '#lib/components/ui/load-error/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Card, CardContent } from '#lib/components/ui/card/index.js';
	import { Avatar } from '#lib/components/ui/avatar/index.js';
	import { FilterBar } from '#lib/components/ui/filter-bar/index.js';
	import { Pagination } from '#lib/components/ui/pagination/index.js';
	import { EmptyState, NoResults } from '#lib/components/ui/empty-state/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { createFilteredList } from '#lib/utils/filtered-list.svelte.js';
	import { getErrorMessage } from '#lib/utils/index.js';
	import { Plus, UsersRound } from '@lucide/svelte';

	let { data } = $props();

	let teams: TeamResponse[] = $state([]);
	let pageSize = $state(DEFAULT_PAGE_SIZE);
	$effect.pre(() => {
		teams = data.teams;
		pageSize = data.pageSize;
	});

	let searchQuery = $state(page.url.searchParams.get('search') ?? '');
	const hasActiveFilters = $derived(searchQuery !== '');

	function updateUrl(targetPage: number) {
		return buildListUrl(page.url, { search: searchQuery || undefined }, targetPage, pageSize);
	}

	const list = createFilteredList({
		pageSize: 20,
		serverTotal: () => data.total,
		serverPage: () => data.currentPage,
		load: async (targetPage, signal) => {
			goto(updateUrl(targetPage), { shallow: true, replace: true });
			const response = await listTeams({
				query: { page: targetPage, page_size: pageSize, search: searchQuery || undefined },
				signal,
				throwOnError: true
			});
			if (signal.aborted) return undefined;
			teams = response.items;
			return { total: response.total, page: response.page };
		},
		onError: (err) => getErrorMessage(err, m.errors_failedtoloaddata())
	});

	const currentPage = $derived(list.page);
	const totalPages = $derived(list.totalPages);

	const handleSearchInput = () => list.search();
	const goToPage = (targetPage: number) => list.goTo(targetPage);

	function clearSearch() {
		searchQuery = '';
		void list.apply();
	}

	onMount(() => list.dispose);
</script>

<DashboardPageMeta title={m.teams_title()} />

<div class="space-y-6">
	<PageHeader title={m.teams_title()}>
		{#snippet actions()}
			<Button href="/dashboard/teams/new">
				<Plus class="h-4 w-4" />
				{m.teams_createteam()}
			</Button>
		{/snippet}
	</PageHeader>

	{#if list.error}
		<LoadError message={list.error} onRetry={() => list.reload()} />
	{/if}

	{#if list.total === 0 && !hasActiveFilters}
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
				{#if list.isPending}
					<div class="bg-background/40 absolute inset-0 z-10 flex items-start justify-center rounded-lg pt-12">
						<Spinner />
					</div>
				{/if}
				<div class={list.isPending ? 'pointer-events-none opacity-50 transition-opacity' : 'transition-opacity'}>
					<div class="grid gap-4 @xl:grid-cols-2 @4xl:grid-cols-3">
						{#each teams as team (team.id)}
							<a href="/dashboard/teams/{team.id}" class="block">
								<Card class="card-interactive h-full">
									<CardContent class="space-y-3 pt-6">
										<div class="flex items-center justify-between gap-2">
											<h3 class="truncate font-medium" title={team.name}>{team.name}</h3>
											<span
												class="text-muted-foreground flex shrink-0 items-center gap-1 text-xs"
												title={m.teams_memberscount({ count: team.members.length })}
											>
												<UsersRound class="h-3.5 w-3.5" aria-hidden="true" />
												<span aria-hidden="true">{team.members.length}</span>
												<span class="sr-only">{m.teams_memberscount({ count: team.members.length })}</span>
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
							totalItems={list.total}
							{pageSize}
							isLoading={list.isLoading}
							onchange={goToPage}
						/>
					</div>
				</div>
			</div>
		{/if}
	{/if}
</div>
