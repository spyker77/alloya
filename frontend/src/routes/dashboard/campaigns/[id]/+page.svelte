<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { campaignStatusLabel, callStatusLabel } from '$lib/i18n/lookups.js';
	import { untrack } from 'svelte';
	import { goto } from '$app/navigation';
	import {
		cloneCampaign,
		deleteCampaign as apiDeleteCampaign,
		getCampaign,
		getCampaignStats,
		listCampaignCalls,
		pauseCampaign as apiPauseCampaign,
		rerunCampaign as apiRerunCampaign,
		startCampaign as apiStartCampaign,
		stopCampaign as apiStopCampaign,
		updateCampaign
	} from '$lib/api/generated';
	import type {
		CampaignResponse as Campaign,
		CampaignStatsResponse as CampaignStats,
		CallResponse as Call
	} from '$lib/api/generated';

	import { toast } from 'svelte-sonner';
	import {
		Play,
		Pause,
		Square,
		Copy,
		RefreshCw,
		Megaphone,
		Phone,
		Users,
		CircleCheck,
		BarChart3,
		CircleX
	} from 'lucide-svelte';
	import { Button } from '$lib/components/ui/button';
	import { ConfirmDialog } from '$lib/components/ui/confirm-dialog';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Card, CardContent, CardHeader } from '$lib/components/ui/card';
	import { StatCard } from '$lib/components/ui/stat-card';
	import { Badge } from '$lib/components/ui/badge';
	import { Table, TableBody, TableCell, TableHeader, TableRow, SortableTableHead } from '$lib/components/ui/table';
	import { Pagination } from '$lib/components/ui/pagination';
	import { EmptyState } from '$lib/components/ui/empty-state';
	import { MobileSortSelector } from '$lib/components/ui/mobile-sort-selector';
	import { CampaignForm } from '$lib/components/campaign-form';
	import {
		formatDate,
		formatDuration,
		formatCostMinor,
		formatNumber,
		getErrorMessage,
		toggleSort,
		type SortDirection
	} from '$lib/utils';
	import { PageHeader } from '$lib/components/ui/page-header';
	import { TabNavigation } from '$lib/components/ui/tab-navigation';
	import { getStatusBadgeVariant, CampaignStatus, ScheduleType, type ScheduleTypeType } from '$lib/constants';

	type Tab = 'config' | 'calls';

	let { data } = $props();

	let activeTab: Tab = $state('config');
	let campaign: Campaign | null = $state(null);
	let stats: CampaignStats | null = $state(null);
	let assistants = $derived(data.assistants);
	let calls: Call[] = $state([]);
	let totalCalls = $state(0);
	let callsPage = $state(1);
	const callsPageSize = 10;
	const totalCallPages = $derived(Math.ceil(totalCalls / callsPageSize) || 1);
	let isLoadingCalls = $state(false);

	$effect.pre(() => {
		campaign = data.campaign;
		stats = data.stats;
		calls = data.calls;
		totalCalls = data.totalCalls;
	});

	// Calls sorting (client-side on current page)
	type SortColumn = 'number' | 'duration' | 'cost' | 'status' | 'date';
	let sortColumn = $state<SortColumn>('date');
	let sortDirection = $state<SortDirection>('desc');

	function handleSort(column: SortColumn) {
		const result = toggleSort(sortColumn, sortDirection, column, ['date']);
		sortColumn = result.column;
		sortDirection = result.direction;
	}

	const sortedCalls = $derived.by(() => {
		const callsArr = calls ?? [];
		if (!sortColumn) return callsArr;

		return [...callsArr].sort((a, b) => {
			let comparison = 0;
			switch (sortColumn) {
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
					comparison = a.status.localeCompare(b.status);
					break;
			}
			return sortDirection === 'asc' ? comparison : -comparison;
		});
	});

	async function fetchCalls(page: number) {
		if (!campaign) return;
		isLoadingCalls = true;
		try {
			const res = await listCampaignCalls({
				path: { campaign_id: campaign.id },
				query: { page, page_size: callsPageSize },
				throwOnError: true
			});
			calls = res.items;
			totalCalls = res.total;
			callsPage = page;
		} catch {
			toast.error(m.errors_failedtoupdate());
		} finally {
			isLoadingCalls = false;
		}
	}

	let isLoading = $state(false);
	let isSaving = $state(false);
	let isActioning = $state(false);
	let isDeleting = $state(false);
	let isCloning = $state(false);

	let formRef = $state<CampaignForm>();

	// Confirmation dialog state
	let showStopDialog = $state(false);
	let showDeleteDialog = $state(false);
	let showRerunDialog = $state(false);
	let isRerunning = $state(false);

	// Editable form state
	let name = $state('');
	let description = $state('');
	let assistantId = $state('');
	let scheduleType = $state<ScheduleTypeType>(ScheduleType.IMMEDIATE);
	let scheduledAt = $state('');
	let cronExpression = $state('');
	let callList = $state<Array<{ phone: string; name?: string | null }>>([]);

	// Check if campaign can be edited (draft and paused campaigns)
	const canEdit = $derived.by(
		() =>
			campaign?.status === CampaignStatus.DRAFT ||
			campaign?.status === CampaignStatus.PAUSED ||
			campaign?.status === CampaignStatus.SCHEDULED
	);

	// Re-fetch campaign data after actions (start/pause/stop)
	async function reloadData() {
		if (!campaign) return;
		const id = campaign.id;
		const [freshCampaign, freshStats] = await Promise.all([
			getCampaign({ path: { campaign_id: id }, throwOnError: true }),
			getCampaignStats({ path: { campaign_id: id }, throwOnError: true })
		]);
		campaign = freshCampaign;
		stats = freshStats;

		try {
			const callsRes = await listCampaignCalls({ path: { campaign_id: id }, throwOnError: true });
			calls = callsRes.items;
		} catch {
			// Campaign calls endpoint may fail for new campaigns
		}
	}

	// Populate form fields from load function data; re-populate when data changes (e.g. after navigation).
	// untrack prevents Svelte from deep-tracking every property read,
	// which would cause the effect to re-fire whenever any form state changes.
	$effect(() => {
		const campaign_data = data.campaign;
		untrack(() => {
			if (!campaign_data) return;
			name = campaign_data.name;
			description = campaign_data.description || '';
			assistantId = campaign_data.assistant_id;
			scheduleType = campaign_data.schedule_type as ScheduleTypeType;
			scheduledAt = campaign_data.scheduled_at ? campaign_data.scheduled_at.slice(0, 16) : '';
			cronExpression = campaign_data.cron_expression || '';
			if (campaign_data.call_list && Array.isArray(campaign_data.call_list)) {
				callList = campaign_data.call_list;
			}
		});
	});

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();
		if (!campaign) return;

		const isValid = await formRef?.validate();
		if (!isValid) return;

		isSaving = true;
		try {
			await updateCampaign({
				path: { campaign_id: campaign.id },
				body: {
					name,
					description: description || null,
					schedule_type: scheduleType,
					scheduled_at: scheduleType === ScheduleType.SCHEDULED && scheduledAt ? scheduledAt : null,
					cron_expression: scheduleType === ScheduleType.RECURRING ? cronExpression : null,
					call_list: callList
				},
				throwOnError: true
			});

			toast.success(m.toasts_campaignupdated());
			goto('/dashboard/campaigns');
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtoupdate()));
		} finally {
			isSaving = false;
		}
	}

	async function startCampaign() {
		if (!campaign) return;
		isActioning = true;
		try {
			await apiStartCampaign({ path: { campaign_id: campaign.id }, throwOnError: true });
			toast.success(m.toasts_campaignstarted());
			await reloadData();
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtoupdate()));
		} finally {
			isActioning = false;
		}
	}

	async function pauseCampaign() {
		if (!campaign) return;
		isActioning = true;
		try {
			await apiPauseCampaign({ path: { campaign_id: campaign.id }, throwOnError: true });
			toast.success(m.toasts_campaignpaused());
			await reloadData();
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtoupdate()));
		} finally {
			isActioning = false;
		}
	}

	function stopCampaign() {
		if (!campaign) return;
		showStopDialog = true;
	}

	async function confirmStopCampaign() {
		if (!campaign) return;
		showStopDialog = false;
		isActioning = true;
		try {
			await apiStopCampaign({ path: { campaign_id: campaign.id }, throwOnError: true });
			toast.success(m.toasts_campaignstopped());
			await reloadData();
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtoupdate()));
		} finally {
			isActioning = false;
		}
	}

	function deleteCampaign() {
		if (!campaign) return;
		showDeleteDialog = true;
	}

	async function confirmDeleteCampaign() {
		if (!campaign) return;
		showDeleteDialog = false;
		isDeleting = true;
		try {
			await apiDeleteCampaign({ path: { campaign_id: campaign.id }, throwOnError: true });
			toast.success(m.toasts_campaigndeleted());
			goto('/dashboard/campaigns');
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtodelete()));
		} finally {
			isDeleting = false;
		}
	}

	async function handleClone() {
		if (!campaign) return;
		isCloning = true;
		try {
			const cloned = await cloneCampaign({ path: { campaign_id: campaign.id }, throwOnError: true });
			toast.success(m.toasts_campaigncloned());
			goto(`/dashboard/campaigns/${cloned.id}`);
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtoclonecampaign()));
		} finally {
			isCloning = false;
		}
	}

	function rerunCampaign() {
		if (!campaign) return;
		showRerunDialog = true;
	}

	async function confirmRerunCampaign() {
		if (!campaign) return;
		showRerunDialog = false;
		isRerunning = true;
		try {
			await apiRerunCampaign({ path: { campaign_id: campaign.id }, throwOnError: true });
			toast.success(m.toasts_campaignrerun());
			await reloadData();
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtoupdate()));
		} finally {
			isRerunning = false;
		}
	}

	function switchTab(tab: Tab) {
		activeTab = tab;
	}
</script>

<div class="space-y-8">
	<!-- Header with actions -->
	<PageHeader
		backHref="/dashboard/campaigns"
		title={campaign?.name ?? m.campaigns_title()}
		description={canEdit ? m.campaigns_editcampaign() : m.campaigns_viewcampaign()}
	>
		{#snippet titleExtra()}
			{#if campaign}
				<Badge variant={getStatusBadgeVariant(campaign.status)}>
					{campaignStatusLabel(campaign.status)}
				</Badge>
			{/if}
		{/snippet}
		{#snippet actions()}
			{#if campaign}
				{#if campaign.status === CampaignStatus.DRAFT || campaign.status === CampaignStatus.PAUSED}
					<Button onclick={startCampaign} disabled={isActioning || isDeleting || isSaving}>
						{#if isActioning}
							<Spinner size="sm" class="mr-2" />
						{:else}
							<Play class="mr-2 h-4 w-4" />
						{/if}
						{m.campaigns_actions_start()}
					</Button>
				{/if}
				{#if campaign.status === CampaignStatus.RUNNING || campaign.status === CampaignStatus.SCHEDULED}
					<Button variant="outline" onclick={pauseCampaign} disabled={isActioning || isDeleting || isSaving}>
						{#if isActioning}
							<Spinner size="sm" class="mr-2" />
						{:else}
							<Pause class="mr-2 h-4 w-4" />
						{/if}
						{m.campaigns_actions_pause()}
					</Button>
				{/if}
				{#if campaign.status !== CampaignStatus.COMPLETED && campaign.status !== CampaignStatus.STOPPED}
					<Button variant="outline" onclick={stopCampaign} disabled={isActioning || isDeleting || isSaving}>
						<Square class="mr-2 h-4 w-4" />
						{m.campaigns_actions_stop()}
					</Button>
				{/if}
				{#if campaign.status === CampaignStatus.COMPLETED || campaign.status === CampaignStatus.STOPPED}
					<Button variant="outline" onclick={rerunCampaign} disabled={isRerunning || isCloning || isDeleting}>
						{#if isRerunning}
							<Spinner size="sm" class="mr-2" />
						{:else}
							<RefreshCw class="mr-2 h-4 w-4" />
						{/if}
						{m.campaigns_rerun()}
					</Button>
					<Button variant="outline" onclick={handleClone} disabled={isCloning || isRerunning || isDeleting}>
						{#if isCloning}
							<Spinner size="sm" class="mr-2" />
						{:else}
							<Copy class="mr-2 h-4 w-4" />
						{/if}
						{m.campaigns_clone()}
					</Button>
				{/if}
			{/if}
		{/snippet}
	</PageHeader>

	<!-- Tab navigation -->
	<TabNavigation
		tabs={[
			{ id: 'config', label: m.campaigns_tabs_overview(), icon: Megaphone },
			{ id: 'calls', label: m.calls_title(), icon: Phone }
		]}
		{activeTab}
		onTabChange={(tab) => switchTab(tab as Tab)}
	/>

	<!-- Configuration Tab -->
	{#if activeTab === 'config'}
		{#if isLoading}
			<div class="space-y-6">
				{#each Array(4) as _, i (i)}
					<Card>
						<CardHeader>
							<div class="skeleton-shimmer h-6 w-32 rounded"></div>
							<div class="skeleton-shimmer mt-1 h-4 w-48 rounded"></div>
						</CardHeader>
						<CardContent class="space-y-4">
							<div class="grid gap-4 md:grid-cols-2">
								<div class="space-y-2">
									<div class="skeleton-shimmer h-4 w-16 rounded"></div>
									<div class="skeleton-shimmer h-10 w-full rounded"></div>
								</div>
								<div class="space-y-2">
									<div class="skeleton-shimmer h-4 w-20 rounded"></div>
									<div class="skeleton-shimmer h-10 w-full rounded"></div>
								</div>
							</div>
						</CardContent>
					</Card>
				{/each}
			</div>
		{:else if campaign}
			<form onsubmit={handleSubmit} novalidate class="space-y-6">
				<!-- Stats Cards -->
				<div class="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
					<StatCard title={m.campaigns_stats_totalcontacts()} icon={Users}>
						{#snippet value()}{stats?.total_contacts ?? 0}{/snippet}
					</StatCard>
					<StatCard title={m.campaigns_stats_completed()} icon={CircleCheck}>
						{#snippet value()}{stats?.completed_calls ?? 0}{/snippet}
					</StatCard>
					<StatCard title={m.campaigns_stats_successful()} icon={BarChart3}>
						{#snippet value()}{stats?.successful_calls ?? 0}{/snippet}
						{#snippet subtitle()}<p class="text-muted-foreground text-xs">
								{formatNumber(stats?.success_rate ?? 0, 1)}%
							</p>{/snippet}
					</StatCard>
					<StatCard title={m.campaigns_stats_failed()} icon={CircleX}>
						{#snippet value()}{stats?.failed_calls ?? 0}{/snippet}
					</StatCard>
				</div>

				<CampaignForm
					bind:this={formRef}
					bind:name
					bind:description
					bind:assistantId
					bind:scheduleType
					bind:scheduledAt
					bind:cronExpression
					bind:callList
					{assistants}
					disabled={!canEdit || isSaving}
				/>

				<!-- Actions -->
				<div class="flex items-center justify-between">
					<div class="flex gap-4">
						{#if canEdit}
							<Button type="submit" disabled={isSaving || isDeleting || isActioning}>
								{#if isSaving}
									<Spinner />
								{/if}
								{m.assistants_savechanges()}
							</Button>
						{/if}
						<Button variant="outline" href="/dashboard/campaigns" disabled={isSaving || isDeleting}>
							{m.common_cancel()}
						</Button>
					</div>
					{#if campaign.status === CampaignStatus.DRAFT || campaign.status === CampaignStatus.COMPLETED || campaign.status === CampaignStatus.STOPPED}
						<Button variant="destructive" onclick={deleteCampaign} disabled={isSaving || isDeleting || isActioning}>
							{#if isDeleting}
								<Spinner />
							{/if}
							{m.common_delete()}
						</Button>
					{/if}
				</div>
			</form>
		{/if}
	{/if}

	<!-- Calls Tab -->
	{#if activeTab === 'calls'}
		{#if isLoadingCalls}
			<div class="flex items-center justify-center py-12">
				<Spinner size="md" />
			</div>
		{:else if calls.length === 0}
			<EmptyState
				icon={Phone}
				title={m.calls_nocalls()}
				description={m.campaigns_stats_completed() +
					': ' +
					(stats?.completed_calls ?? 0) +
					' · ' +
					m.campaigns_stats_totalcontacts() +
					': ' +
					(stats?.total_contacts ?? 0)}
			/>
		{:else}
			<!-- Mobile card view -->
			<div class="md:hidden">
				<MobileSortSelector
					options={[
						{ column: 'date', direction: 'desc', label: m.calls_table_created() + ' ↓' },
						{ column: 'date', direction: 'asc', label: m.calls_table_created() + ' ↑' },
						{ column: 'number', direction: 'asc', label: m.calls_table_number() + ' ↑' },
						{ column: 'number', direction: 'desc', label: m.calls_table_number() + ' ↓' },
						{ column: 'duration', direction: 'desc', label: m.calls_table_duration() + ' ↓' },
						{ column: 'duration', direction: 'asc', label: m.calls_table_duration() + ' ↑' },
						{ column: 'cost', direction: 'desc', label: m.calls_details_cost() + ' ↓' },
						{ column: 'cost', direction: 'asc', label: m.calls_details_cost() + ' ↑' },
						{ column: 'status', direction: 'desc', label: m.calls_table_status() + ' ↓' },
						{ column: 'status', direction: 'asc', label: m.calls_table_status() + ' ↑' }
					]}
					{sortColumn}
					{sortDirection}
					onSortChange={(col, dir) => {
						sortColumn = col as SortColumn;
						sortDirection = dir;
					}}
				/>
				<div class="grid gap-3">
					{#each sortedCalls as call (call.id)}
						<a href="/dashboard/calls/{call.id}" class="block">
							<Card class="hover:bg-muted/50 transition-colors">
								<CardContent class="p-4">
									<div class="flex items-start justify-between gap-3">
										<div class="min-w-0 flex-1">
											<p class="truncate font-medium">{call.called_number}</p>
											<div class="text-muted-foreground mt-1 flex flex-wrap items-center gap-2 text-sm">
												<span>{formatDuration(call.duration)}</span>
												{#if call.billed_cost}<span>• {formatCostMinor(call.billed_cost, call.currency)}</span>{/if}
											</div>
											<p class="text-muted-foreground mt-1 text-xs">
												{formatDate(call.created_at)}
											</p>
										</div>
										<Badge variant={getStatusBadgeVariant(call.status)}>
											{callStatusLabel(call.status)}
										</Badge>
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
									column="number"
									label={m.calls_table_number()}
									{sortColumn}
									{sortDirection}
									ontoggle={handleSort}
								/>
								<SortableTableHead
									column="duration"
									label={m.calls_table_duration()}
									{sortColumn}
									{sortDirection}
									ontoggle={handleSort}
								/>
								<SortableTableHead
									column="cost"
									label={m.calls_details_cost()}
									{sortColumn}
									{sortDirection}
									ontoggle={handleSort}
								/>
								<SortableTableHead
									column="status"
									label={m.calls_table_status()}
									{sortColumn}
									{sortDirection}
									ontoggle={handleSort}
								/>
								<SortableTableHead
									column="date"
									label={m.calls_table_created()}
									{sortColumn}
									{sortDirection}
									ontoggle={handleSort}
								/>
							</TableRow>
						</TableHeader>
						<TableBody>
							{#each sortedCalls as call (call.id)}
								<TableRow
									class="cursor-pointer"
									onclick={() => goto(`/dashboard/calls/${call.id}`)}
									role="button"
									tabindex={0}
									onkeydown={(e) => e.key === 'Enter' && goto(`/dashboard/calls/${call.id}`)}
								>
									<TableCell>
										<span class="font-medium">{call.called_number}</span>
									</TableCell>
									<TableCell>{formatDuration(call.duration)}</TableCell>
									<TableCell>{call.billed_cost ? formatCostMinor(call.billed_cost, call.currency) : '-'}</TableCell>
									<TableCell>
										<Badge variant={getStatusBadgeVariant(call.status)}>
											{callStatusLabel(call.status)}
										</Badge>
									</TableCell>
									<TableCell>
										<span class="text-muted-foreground text-sm">
											{formatDate(call.created_at)}
										</span>
									</TableCell>
								</TableRow>
							{/each}
						</TableBody>
					</Table>
				</div>
			</Card>

			<!-- Pagination -->
			{#if totalCallPages > 1}
				<Pagination
					currentPage={callsPage}
					totalPages={totalCallPages}
					totalItems={totalCalls}
					pageSize={callsPageSize}
					isLoading={isLoadingCalls}
					onchange={fetchCalls}
				/>
			{/if}
		{/if}
	{/if}
</div>

<!-- Cancel Campaign Confirmation Dialog -->
<ConfirmDialog
	bind:open={showStopDialog}
	title={m.campaigns_confirmcancel()}
	description={m.campaigns_confirmcancel()}
	loading={isActioning}
	onConfirm={confirmStopCampaign}
/>

<!-- Rerun Campaign Confirmation Dialog -->
<ConfirmDialog
	bind:open={showRerunDialog}
	title={m.campaigns_confirmrerun()}
	description={m.campaigns_confirmrerundesc()}
	loading={isRerunning}
	onConfirm={confirmRerunCampaign}
/>

<!-- Delete Campaign Confirmation Dialog -->
<ConfirmDialog
	bind:open={showDeleteDialog}
	title={m.campaigns_confirmdelete()}
	description={m.campaigns_confirmdelete()}
	loading={isDeleting}
	onConfirm={confirmDeleteCampaign}
/>
