<script lang="ts">
	import * as mShared from '#lib/i18n/messages-shared.js';
	import { AssistantGuidelineStatus } from '#lib/constants.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { tick, untrack } from 'svelte';
	import { listAssistantGuidelines, updateAssistantGuideline } from '#lib/api/generated/index.js';
	import type {
		AssistantGuidelineResponse,
		AssistantGuidelineStatusCounts,
		AssistantGuidelineStatusEnum
	} from '#lib/api/generated/index.js';
	import { Card, CardContent } from '#lib/components/ui/card/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { EmptyState } from '#lib/components/ui/empty-state/index.js';
	import { LoadError } from '#lib/components/ui/load-error/index.js';
	import { Pagination } from '#lib/components/ui/pagination/index.js';
	import { SegmentedControl } from '#lib/components/ui/segmented-control/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { SectionHeader } from '#lib/components/ui/section-header/index.js';
	import { ChatBubble } from '#lib/components/ui/chat-bubble/index.js';
	import { ArrowRight, ChevronDown, History, RotateCcw, Undo2 } from '@lucide/svelte';
	import { formatDateShort, formatTime, getErrorMessage, groupPositions, speakerRole } from '#lib/utils/index.js';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { daysBetween, groupByDay } from '#lib/utils/learning-journal.js';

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
	let requestedFilter: Filter = $state('all');
	let filter: Filter = $state('all');
	let expanded: string[] = $state([]);
	let pendingStatus = $state<{ id: string; next: AssistantGuidelineStatusEnum } | null>(null);
	let section = $state<HTMLDivElement>();

	const totalPages = $derived(Math.max(1, Math.ceil(total / PAGE_SIZE)));
	const groups = $derived(groupByDay(guidelines));
	const journalSize = $derived(counts.active + counts.reverted);

	const fetchPage = createResource(
		async (signal) => {
			const wantedPage = requestedPage;
			const wantedFilter = requestedFilter;
			const result = await listAssistantGuidelines({
				path: { assistant_id: assistantId },
				query: {
					page: wantedPage,
					page_size: PAGE_SIZE,
					...(wantedFilter !== 'all' && { status: wantedFilter })
				},
				signal,
				throwOnError: true
			});
			if (signal.aborted) return;
			if (filter !== wantedFilter || page !== wantedPage) expanded = [];
			filter = wantedFilter;
			guidelines = result.items;
			total = result.total;
			counts = result.counts;
			page = wantedPage;
			loaded = true;
		},
		{
			onError: () => {
				requestedFilter = filter;
				requestedPage = page;
				return m.errors_loadingdata();
			},
			toast: true
		}
	);

	$effect(() => {
		void assistantId;
		untrack(() => {
			filter = 'all';
			requestedFilter = 'all';
			loaded = false;
			page = 1;
			requestedPage = 1;
			expanded = [];
			void fetchPage.run();
		});
	});

	const setStatus = createResource(
		async () => {
			const target = pendingStatus;
			if (!target) return;
			await updateAssistantGuideline({
				path: { assistant_id: assistantId, guideline_id: target.id },
				body: { status: target.next },
				throwOnError: true
			});
			await fetchPage.run();
		},
		{ onError: (err) => getErrorMessage(err, m.assistants_learning_revertfailed()), toast: true }
	);

	async function toggleStatus(guideline: AssistantGuidelineResponse) {
		pendingStatus = {
			id: guideline.id,
			next:
				guideline.status === AssistantGuidelineStatus.ACTIVE
					? AssistantGuidelineStatus.REVERTED
					: AssistantGuidelineStatus.ACTIVE
		};
		await setStatus.run();
		pendingStatus = null;
	}

	async function goToPage(target: number) {
		if (target === page) return;
		requestedPage = target;
		await fetchPage.run();
		if (page !== target) return;
		await tick();
		section?.scrollIntoView({ block: 'start' });
	}

	async function applyFilter(id: string) {
		if (id === filter && !fetchPage.isLoading) return;
		requestedFilter = id as Filter;
		requestedPage = 1;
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
		{ id: 'all', label: `${m.calls_filters_all()} · ${journalSize}` },
		{ id: 'active', label: `${m.assistants_learning_status_active()} · ${counts.active}` },
		{ id: 'reverted', label: `${m.assistants_learning_status_reverted()} · ${counts.reverted}` }
	]);
</script>

{#if fetchPage.isLoading && !loaded}
	<div class="space-y-6">
		{#each Array.from({ length: 3 }) as _, i (i)}
			<Card>
				<CardContent class="space-y-3 p-5">
					<div class="skeleton-shimmer h-4 w-28 rounded-sm"></div>
					<div class="skeleton-shimmer h-5 w-3/4 rounded-sm"></div>
				</CardContent>
			</Card>
		{/each}
	</div>
{:else if fetchPage.error && !loaded}
	<LoadError message={fetchPage.error} onRetry={() => void fetchPage.run()} />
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
	<div class="scroll-mt-4 space-y-6" bind:this={section} aria-busy={fetchPage.isLoading}>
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
					bind:value={() => filter, applyFilter}
					disabled={fetchPage.isPending}
					options={segments.map((segment) => ({ value: segment.id, label: segment.label }))}
				/>
			</div>
		</SectionHeader>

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
													<span class="text-muted-foreground text-xs">{formatTime(guideline.created_at)}</span>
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
										{#if isOpen}
											{@const positions = groupPositions(guideline.excerpt_turns, (turn) => turn.speaker)}
											<CardContent class="p-5 pt-0">
												<div class="space-y-4">
													<p class="text-muted-foreground text-sm leading-relaxed">{guideline.reason}</p>
													<div class="space-y-1">
														{#each guideline.excerpt_turns as turn, i (i)}
															<ChatBubble
																content={turn.text}
																role={speakerRole(turn.speaker)}
																isFirstInGroup={positions[i].isFirstInGroup}
																isLastInGroup={positions[i].isLastInGroup}
																class={positions[i].isFirstInGroup && i !== 0 ? 'mt-3' : ''}
															/>
														{/each}
													</div>
													<div class="flex flex-wrap items-center gap-3">
														{#if guideline.source_call_id}
															<a
																href={`/dashboard/calls/${guideline.source_call_id}`}
																class="text-primary duration-fast inline-flex items-center gap-1.5 text-sm font-medium transition-colors hover:underline"
															>
																{m.assistants_learning_call()}
																<ArrowRight class="h-4 w-4" aria-hidden="true" />
															</a>
														{/if}
														<Button
															class="ml-auto"
															variant="outline"
															size="sm"
															loading={setStatus.isLoading && pendingStatus?.id === guideline.id}
															onclick={() => toggleStatus(guideline)}
														>
															{#if guideline.status === AssistantGuidelineStatus.ACTIVE}
																<Undo2 class="h-4 w-4" aria-hidden="true" />
																{m.assistants_learning_revert()}
															{:else}
																<RotateCcw class="h-4 w-4" aria-hidden="true" />
																{m.assistants_learning_restore()}
															{/if}
														</Button>
													</div>
												</div>
											</CardContent>
										{/if}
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
