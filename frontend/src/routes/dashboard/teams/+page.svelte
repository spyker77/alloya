<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { goto } from '$app/navigation';
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';
	import PageHeader from '$lib/components/ui/page-header/page-header.svelte';
	import { Button } from '$lib/components/ui/button';
	import { Card, CardContent } from '$lib/components/ui/card';
	import { Avatar } from '$lib/components/ui/avatar';
	import { FilterBar } from '$lib/components/ui/filter-bar';
	import { Pagination } from '$lib/components/ui/pagination';
	import { EmptyState, NoResults } from '$lib/components/ui/empty-state';
	import { Plus, UsersRound } from 'lucide-svelte';

	let { data } = $props();

	// svelte-ignore state_referenced_locally
	let search = $state(data.search);
	let debounce: ReturnType<typeof setTimeout>;

	const totalPages = $derived(Math.max(1, Math.ceil(data.total / data.pageSize)));

	function navigate(params: { search?: string; page?: number }) {
		const url = new URL('/dashboard/teams', window.location.origin);
		const nextSearch = params.search ?? search;
		if (nextSearch) url.searchParams.set('search', nextSearch);
		if (params.page && params.page > 1) url.searchParams.set('page', String(params.page));
		goto(`${url.pathname}${url.search}`, { keepFocus: true, noScroll: true });
	}

	function onSearchInput() {
		clearTimeout(debounce);
		debounce = setTimeout(() => navigate({ search, page: 1 }), 300);
	}

	function clearSearch() {
		search = '';
		navigate({ search: '', page: 1 });
	}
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

	{#if data.total === 0 && !data.search}
		<!-- Header always shows "Создать команду" — the empty state intentionally omits a duplicate CTA. -->
		<EmptyState icon={UsersRound} title={m.teams_empty_title()} description={m.teams_empty_description()} />
	{:else}
		<FilterBar
			bind:searchValue={search}
			searchPlaceholder={m.teams_searchplaceholder()}
			hasActiveFilters={!!data.search}
			onClear={clearSearch}
			{onSearchInput}
		/>

		{#if data.teams.length === 0}
			<NoResults onClear={clearSearch} />
		{:else}
			<div class="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
				{#each data.teams as team (team.id)}
					<a href="/dashboard/teams/{team.id}" class="block">
						<Card class="card-interactive h-full">
							<CardContent class="space-y-3 pt-6">
								<div class="flex items-start justify-between gap-2">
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
									<div class="flex -space-x-2">
										{#each team.members.slice(0, 6) as member (member.id)}
											<div class="ring-card rounded-full ring-2">
												<Avatar name={member.name} seed={member.id} size="xs" />
											</div>
										{/each}
									</div>
								{/if}
							</CardContent>
						</Card>
					</a>
				{/each}
			</div>

			<Pagination
				currentPage={data.currentPage}
				{totalPages}
				totalItems={data.total}
				pageSize={data.pageSize}
				onchange={(page) => navigate({ page })}
			/>
		{/if}
	{/if}
</div>
