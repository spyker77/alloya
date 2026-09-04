<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import { AssistantGuidelineStatus } from '$lib/constants';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { tick, untrack } from 'svelte';
	import { listAssistantGuidelines } from '$lib/api/generated';
	import type {
		AssistantGuidelineResponse,
		AssistantGuidelineStatusCounts,
		AssistantGuidelineStatusEnum
	} from '$lib/api/generated';
	import { Card, CardContent } from '$lib/components/ui/card';
	import { Badge } from '$lib/components/ui/badge';
	import { Button } from '$lib/components/ui/button';
	import { EmptyState } from '$lib/components/ui/empty-state';
	import { Pagination } from '$lib/components/ui/pagination';
	import { StatCard, StatCardSkeleton } from '$lib/components/ui/stat-card';
	import { SegmentedControl } from '$lib/components/ui/segmented-control';
	import { Select } from '$lib/components/ui/select';
	import { SectionHeader } from '$lib/components/ui/section-header';
	import { ArrowRight, CalendarClock, ChevronDown, CircleCheck, History, Undo2 } from 'lucide-svelte';
	import { formatDate, formatDateShort } from '$lib/utils';
	import { createResource } from '$lib/utils/resource.svelte';
	import { daysBetween, groupByDay } from '$lib/utils/learning-journal';

	let {
		assistantId,
		selfImproveEnabled = true,
		onenable
	}: { assistantId: string; selfImproveEnabled?: boolean; onenable?: () => void } = $props();

	type Filter = 'all' | AssistantGuidelineStatusEnum;
	const PAGE_SIZE = 20;
	const EMPTY_COUNTS: AssistantGuidelineStatusCounts = { active: 0, reverted: 0 };

	let guidelines: AssistantGuidelineResponse[] = $state([]);
	let total = $state(0);
	let counts: AssistantGuidelineStatusCounts = $state(EMPTY_COUNTS);
	let loaded = $state(false);
	let page = $state(1);
	let requestedPage = $state(1);
	let filter: Filter = $state('all');
	let expanded: string[] = $state([]);
	let section = $state<HTMLDivElement>();
	let latestCreatedAt = $state<string | null>(null);

	const totalPages = $derived(Math.max(1, Math.ceil(total / PAGE_SIZE)));
	const groups = $derived(groupByDay(guidelines));
	const journalSize = $derived(counts.active + counts.reverted);

	const fetchPage = createResource(
		async () => {
			const wantedPage = requestedPage;
			const wantedFilter = filter;
			const result = await listAssistantGuidelines({
				path: { assistant_id: assistantId },
				query: {
					page: wantedPage,
					page_size: PAGE_SIZE,
					...(wantedFilter !== 'all' && { status: wantedFilter })
				},
				throwOnError: true
			});
			if (wantedFilter !== filter) return;
			guidelines = result.items;
			total = result.total;
			counts = result.counts;
			page = wantedPage;
			loaded = true;
			if (wantedFilter === 'all' && wantedPage === 1) {
				latestCreatedAt = result.items[0]?.created_at ?? null;
			}
		},
		{ onError: () => m.errors_loadingdata(), toast: true }
	);

	$effect(() => {
		void assistantId;
		untrack(() => {
			void fetchPage.run();
		});
	});

	async function goToPage(target: number) {
		if (target === page) return;
		requestedPage = target;
		await fetchPage.run();
		if (page !== target) return;
		await tick();
		section?.scrollIntoView({ block: 'start' });
	}

	async function applyFilter(id: string) {
		if (id === filter) return;
		filter = id as Filter;
		requestedPage = 1;
		expanded = [];
		await fetchPage.run();
	}

	function toggle(id: string) {
		expanded = expanded.includes(id) ? expanded.filter((open) => open !== id) : [...expanded, id];
	}

	function statusLabel(status: AssistantGuidelineStatusEnum): string {
		switch (status) {
			case AssistantGuidelineStatus.ACTIVE:
				return m.assistants_learning_status_active();
			case AssistantGuidelineStatus.REVERTED:
				return m.assistants_learning_status_reverted();
		}
	}

	function statusVariant(status: AssistantGuidelineStatusEnum): 'success' | 'secondary' {
		if (status === AssistantGuidelineStatus.ACTIVE) return 'success';
		return 'secondary';
	}

	function statusDot(status: AssistantGuidelineStatusEnum): string {
		if (status === AssistantGuidelineStatus.ACTIVE) return 'bg-success';
		return 'bg-muted-foreground';
	}

	function dayLabel(date: Date): string {
		const now = new Date();
		const distance = daysBetween(date, now);
		if (distance === 0) return m.assistants_learning_today();
		if (distance === 1) return m.assistants_learning_yesterday();
		return formatDateShort(date.toISOString(), date.getFullYear() !== now.getFullYear());
	}

	const segments = $derived([
		{ id: 'all', label: m.calls_filters_all() },
		{ id: 'active', label: m.assistants_learning_status_active() },
		{ id: 'reverted', label: m.assistants_learning_status_reverted() }
	]);
</script>

{#if fetchPage.isLoading && !loaded}
	<div class="space-y-6">
		<div class="grid gap-4 @xl:grid-cols-3">
			{#each Array.from({ length: 3 }) as _, i (i)}
				<StatCardSkeleton />
			{/each}
		</div>
		{#each Array.from({ length: 3 }) as _, i (i)}
			<Card>
				<CardContent class="space-y-3 p-5">
					<div class="skeleton-shimmer h-4 w-28 rounded-sm"></div>
					<div class="skeleton-shimmer h-5 w-3/4 rounded-sm"></div>
				</CardContent>
			</Card>
		{/each}
	</div>
{:else if loaded && journalSize === 0}
	<EmptyState
		icon={History}
		title={selfImproveEnabled ? m.assistants_learning_emptytitle() : m.assistants_learning_offtitle()}
		description={selfImproveEnabled ? m.assistants_learning_emptydesc() : m.assistants_learning_offdesc()}
	>
		{#snippet actions()}
			{#if !selfImproveEnabled && onenable}
				<Button onclick={onenable}>{m.assistants_learning_offcta()}</Button>
			{/if}
		{/snippet}
	</EmptyState>
{:else if loaded}
	<div class="scroll-mt-4 space-y-6" bind:this={section}>
		<SectionHeader title={m.assistants_learning_title()} description={m.assistants_learning_titledesc()}>
			<SegmentedControl
				{segments}
				value={filter}
				onchange={applyFilter}
				disabled={fetchPage.isPending}
				class="hidden min-w-max @xl:block"
			/>
			<div class="@xl:hidden">
				<label class="sr-only" for="learning-status">{m.common_status()}</label>
				<Select
					id="learning-status"
					value={filter}
					onchange={applyFilter}
					disabled={fetchPage.isPending}
					options={segments.map((segment) => ({ value: segment.id, label: segment.label }))}
				/>
			</div>
		</SectionHeader>

		<div class="grid gap-4 @xl:grid-cols-3">
			<StatCard title={m.assistants_learning_status_active()} icon={CircleCheck}>
				{#snippet value()}<span class="text-success-700">{counts.active}</span>{/snippet}
				{#snippet subtitle()}<p class="text-muted-foreground text-xs">
						{m.assistants_learning_rules({ count: counts.active })}
					</p>{/snippet}
			</StatCard>
			<StatCard title={m.assistants_learning_status_reverted()} icon={Undo2}>
				{#snippet value()}{counts.reverted}{/snippet}
				{#snippet subtitle()}<p class="text-muted-foreground text-xs">
						{m.assistants_learning_rules({ count: counts.reverted })}
					</p>{/snippet}
			</StatCard>
			<StatCard title={m.assistants_learning_lastchange()} icon={CalendarClock}>
				{#snippet value()}{latestCreatedAt
						? dayLabel(new Date(latestCreatedAt))
						: m.assistants_learning_nochanges()}{/snippet}
				{#snippet subtitle()}<p class="text-muted-foreground text-xs">
						{latestCreatedAt ? formatDate(latestCreatedAt, 'short') : m.assistants_learning_rules({ count: 0 })}
					</p>{/snippet}
			</StatCard>
		</div>

		{#if guidelines.length === 0}
			<p class="text-muted-foreground text-sm">{m.assistants_learning_emptyfiltered()}</p>
		{:else}
			<div class="space-y-8">
				{#each groups as group (group.key)}
					<section class="space-y-3">
						<h3 class="text-muted-foreground text-sm font-medium">{dayLabel(group.date)}</h3>
						<ol class="border-border/60 ml-1.5 space-y-4 border-l pl-6">
							{#each group.items as guideline (guideline.id)}
								{@const isOpen = expanded.includes(guideline.id)}
								<li class="relative">
									<span
										class="ring-background absolute top-6 -left-[31px] h-2.5 w-2.5 rounded-full ring-4 {statusDot(
											guideline.status
										)}"
										aria-hidden="true"
									></span>
									<Card>
										<button
											type="button"
											class="focus-visible:ring-primary/20 w-full cursor-pointer border-0 bg-transparent p-0 text-left focus-visible:ring-2 focus-visible:outline-none"
											aria-expanded={isOpen}
											onclick={() => toggle(guideline.id)}
										>
											<CardContent class="space-y-3 p-5">
												<div class="flex flex-wrap items-center justify-between gap-2">
													<Badge variant={statusVariant(guideline.status)}>{statusLabel(guideline.status)}</Badge>
													<span class="text-muted-foreground text-xs">{formatDate(guideline.created_at, 'medium')}</span
													>
												</div>
												<div class="flex items-start justify-between gap-3">
													<p class="text-base leading-relaxed font-medium">{guideline.guideline}</p>
													<ChevronDown
														class="text-muted-foreground duration-fast mt-0.5 h-5 w-5 shrink-0 transition-transform {isOpen
															? 'rotate-180'
															: ''}"
														aria-hidden="true"
													/>
												</div>
											</CardContent>
										</button>
										<CardContent class="p-5 pt-0">
											{#if isOpen}
												<div class="space-y-4">
													<p class="text-muted-foreground text-sm leading-relaxed">{guideline.reason}</p>
													<blockquote
														class="border-border text-muted-foreground border-l-2 pl-3 text-sm leading-relaxed whitespace-pre-line"
													>
														{guideline.transcript_excerpt}
													</blockquote>
													{#if guideline.source_call_id}
														<a
															href={`/dashboard/calls/${guideline.source_call_id}`}
															class="text-primary duration-fast inline-flex items-center gap-1.5 text-sm font-medium transition-colors hover:underline"
														>
															{m.assistants_learning_call()}
															<ArrowRight class="h-4 w-4" aria-hidden="true" />
														</a>
													{/if}
												</div>
											{/if}
										</CardContent>
									</Card>
								</li>
							{/each}
						</ol>
					</section>
				{/each}
			</div>

			<Pagination
				currentPage={page}
				{totalPages}
				totalItems={total}
				pageSize={PAGE_SIZE}
				isLoading={fetchPage.isLoading}
				onchange={goToPage}
			/>
		{/if}
	</div>
{/if}
