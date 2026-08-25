<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	import { callCostLabel } from '$lib/i18n/lookups-dashboard';
	const m = { ...mShared, ...mDashboard };
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';
	import { untrack } from 'svelte';
	import { goto } from '$app/navigation';
	import {
		cloneCampaign,
		deleteCampaign as apiDeleteCampaign,
		getCampaign,
		getCampaignStats,
		listCampaignCalls,
		pauseCampaign as apiPauseCampaign,
		attestCampaign as apiAttestCampaign,
		rerunCampaign as apiRerunCampaign,
		startCampaign as apiStartCampaign,
		stopCampaign as apiStopCampaign,
		updateCampaign
	} from '$lib/api/generated';
	import type {
		CampaignResponse as Campaign,
		CampaignStatsResponse as CampaignStats,
		CallSummaryResponse as Call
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
		ChartColumn,
		CircleX
	} from 'lucide-svelte';
	import { Button } from '$lib/components/ui/button';
	import { CheckboxRow } from '$lib/components/ui/checkbox-row';
	import { ConfirmDialog } from '$lib/components/ui/confirm-dialog';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Card, CardContent } from '$lib/components/ui/card';
	import { StatCard } from '$lib/components/ui/stat-card';
	import { StatusBadge } from '$lib/components/ui/status-badge';
	import { Table, TableBody, TableCell, TableHeader, TableRow, SortableTableHead } from '$lib/components/ui/table';
	import { Pagination } from '$lib/components/ui/pagination';
	import { EmptyState } from '$lib/components/ui/empty-state';
	import { MobileSortSelector } from '$lib/components/ui/mobile-sort-selector';
	import { CampaignForm } from '$lib/components/campaign-form';
	import {
		formatDate,
		formatDuration,
		formatNumber,
		getErrorMessage,
		toggleSort,
		type SortDirection
	} from '$lib/utils';
	import { PageHeader } from '$lib/components/ui/page-header';
	import { TabNavigation } from '$lib/components/ui/tab-navigation';
	import {
		CallPurpose,
		CampaignStatus,
		SELF_SERVE_CALL_PURPOSES,
		ScheduleType,
		type ScheduleTypeType,
		type SelfServeCallPurpose
	} from '$lib/constants';
	import { SegmentedControl } from '$lib/components/ui/segmented-control';
	import { createResource } from '$lib/utils/resource.svelte';
	import { createConsentGate } from '$lib/utils/consent-gate.svelte';
	import { trackUnsaved } from '$lib/stores/unsaved-changes.svelte';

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

	let pendingCallsPage = $state(1);
	const callsLoad = createResource(
		async () => {
			if (!campaign) return;
			const res = await listCampaignCalls({
				path: { campaign_id: campaign.id },
				query: { page: pendingCallsPage, page_size: callsPageSize },
				throwOnError: true
			});
			calls = res.items;
			totalCalls = res.total;
			callsPage = pendingCallsPage;
		},
		{ onError: () => m.errors_failedtoupdate() }
	);

	$effect(() => {
		if (callsLoad.error) toast.error(callsLoad.error);
	});

	function fetchCalls(page: number) {
		pendingCallsPage = page;
		void callsLoad.run();
	}

	let formRef = $state<CampaignForm>();

	let showStopDialog = $state(false);
	let showDeleteDialog = $state(false);

	// Editable form state
	let name = $state('');
	let description = $state('');
	let assistantId = $state('');
	let scheduleType = $state<ScheduleTypeType>(ScheduleType.IMMEDIATE);
	let scheduledAt = $state('');
	let cronExpression = $state('');
	let callList = $state<Array<{ phone: string; name?: string | null }>>([]);

	const unsavedTracker = trackUnsaved('campaign', () => ({
		name,
		description,
		assistantId,
		scheduleType,
		scheduledAt,
		cronExpression,
		callList
	}));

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

		await callsLoad.run();
	}

	// Re-sync the form only when the loaded record changes (navigation/clone) — not on a same-record
	// data refresh, which would clobber unsaved edits.
	let loadedCampaignId: string | undefined;
	$effect(() => {
		const campaign_data = data.campaign;
		if (!campaign_data || campaign_data.id === loadedCampaignId) return;
		loadedCampaignId = campaign_data.id;
		untrack(() => {
			name = campaign_data.name;
			description = campaign_data.description || '';
			assistantId = campaign_data.assistant_id;
			scheduleType = campaign_data.schedule_type as ScheduleTypeType;
			scheduledAt = campaign_data.scheduled_at ?? '';
			cronExpression = campaign_data.cron_expression || '';
			if (campaign_data.call_list && Array.isArray(campaign_data.call_list)) {
				callList = campaign_data.call_list;
			}
		});
		queueMicrotask(() => unsavedTracker.capture());
	});

	const onApiError = (err: unknown) => getErrorMessage(err, m.errors_failedtoupdate());
	const surfaceErr = (msg: string) => {
		if (msg) toast.error(msg);
	};

	const saveAction = createResource(
		async () => {
			if (!campaign) return;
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
			unsavedTracker.release();
			toast.success(m.toasts_campaignupdated());
			goto('/dashboard/campaigns');
		},
		{ onError: onApiError }
	);

	let callPurpose = $state<SelfServeCallPurpose>(CallPurpose.INFORMING);
	const purposeLabels: Record<SelfServeCallPurpose, string> = {
		[CallPurpose.INFORMING]: m.campaigns_attest_purpose_informing(),
		[CallPurpose.SERVICE]: m.campaigns_attest_purpose_service()
	};
	const purposeHint = $derived(
		callPurpose === CallPurpose.SERVICE
			? m.campaigns_attest_purpose_hint_service()
			: m.campaigns_attest_purpose_hint_informing()
	);

	const consentGate = createConsentGate(async () => {
		if (!campaign) return;
		await apiAttestCampaign({
			path: { campaign_id: campaign.id },
			query: { call_purpose: callPurpose },
			throwOnError: true
		});
	});

	const confirmConsent = createResource(() => consentGate.confirm(), {
		onError: (err) => getErrorMessage(err, m.campaigns_attest_error())
	});

	const startAction = consentGate.guard(
		null,
		createResource(
			async () => {
				if (!campaign) return;
				const prev = campaign.status;
				campaign.status = 'running'; // optimistic
				try {
					await apiStartCampaign({ path: { campaign_id: campaign.id }, throwOnError: true });
					toast.success(m.toasts_campaignstarted());
					await reloadData();
				} catch (err) {
					if (campaign) campaign.status = prev; // rollback
					throw err;
				}
			},
			{ onError: onApiError }
		)
	);

	const pauseAction = createResource(
		async () => {
			if (!campaign) return;
			const prev = campaign.status;
			campaign.status = 'paused'; // optimistic
			try {
				await apiPauseCampaign({ path: { campaign_id: campaign.id }, throwOnError: true });
				toast.success(m.toasts_campaignpaused());
				await reloadData();
			} catch (err) {
				if (campaign) campaign.status = prev; // rollback
				throw err;
			}
		},
		{ onError: onApiError }
	);

	const stopAction = createResource(
		async () => {
			if (!campaign) return;
			await apiStopCampaign({ path: { campaign_id: campaign.id }, throwOnError: true });
			toast.success(m.toasts_campaignstopped());
			await reloadData();
		},
		{ onError: onApiError }
	);

	const deleteAction = createResource(
		async () => {
			if (!campaign) return;
			await apiDeleteCampaign({ path: { campaign_id: campaign.id }, throwOnError: true });
			unsavedTracker.release();
			toast.success(m.toasts_campaigndeleted());
			goto('/dashboard/campaigns');
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtodelete()) }
	);

	const cloneAction = createResource(
		async () => {
			if (!campaign) return;
			const cloned = await cloneCampaign({ path: { campaign_id: campaign.id }, throwOnError: true });
			unsavedTracker.release();
			toast.success(m.toasts_campaigncloned());
			goto(`/dashboard/campaigns/${cloned.id}`);
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtoclonecampaign()) }
	);

	const rerunAction = consentGate.guard(
		m.campaigns_attest_rerun_note(),
		createResource(
			async () => {
				if (!campaign) return;
				await apiRerunCampaign({ path: { campaign_id: campaign.id }, throwOnError: true });
				toast.success(m.toasts_campaignrerun());
				await reloadData();
			},
			{ onError: onApiError }
		)
	);

	$effect(() => surfaceErr(saveAction.error));
	$effect(() => surfaceErr(startAction.error));
	$effect(() => surfaceErr(pauseAction.error));
	$effect(() => surfaceErr(stopAction.error));
	$effect(() => surfaceErr(deleteAction.error));
	$effect(() => surfaceErr(cloneAction.error));
	$effect(() => surfaceErr(rerunAction.error));
	$effect(() => surfaceErr(confirmConsent.error));

	// Cross-disable for buttons in the action group.
	const isActioning = $derived(startAction.isLoading || pauseAction.isLoading || stopAction.isLoading);

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();
		if (!campaign) return;
		const isValid = await formRef?.validate();
		if (!isValid) return;
		await saveAction.run();
	}

	function startCampaign() {
		void startAction.run();
	}
	function pauseCampaign() {
		void pauseAction.run();
	}
	function stopCampaign() {
		if (campaign) showStopDialog = true;
	}
	function confirmStopCampaign() {
		showStopDialog = false;
		void stopAction.run();
	}
	function deleteCampaign() {
		if (campaign) showDeleteDialog = true;
	}
	function confirmDeleteCampaign() {
		showDeleteDialog = false;
		void deleteAction.run();
	}
	function handleClone() {
		void cloneAction.run();
	}
	function rerunCampaign() {
		void rerunAction.run();
	}

	function switchTab(tab: Tab) {
		activeTab = tab;
	}
</script>

<DashboardPageMeta title={campaign?.name ?? m.campaigns_title()} />

<div class="space-y-6">
	<PageHeader
		backHref="/dashboard/campaigns"
		title={campaign?.name ?? m.campaigns_title()}
		description={canEdit ? m.campaigns_editcampaign() : m.campaigns_viewcampaign()}
	>
		{#snippet titleExtra()}
			{#if campaign}
				<StatusBadge kind="campaign" status={campaign.status} />
			{/if}
		{/snippet}
		{#snippet actions()}
			{#if campaign}
				{#if campaign.status === CampaignStatus.DRAFT || campaign.status === CampaignStatus.PAUSED}
					<Button onclick={startCampaign} disabled={isActioning || deleteAction.isLoading || saveAction.isLoading}>
						{#if isActioning}
							<Spinner size="sm" class="mr-2" />
						{:else}
							<Play class="mr-2 h-4 w-4" />
						{/if}
						{m.campaigns_actions_start()}
					</Button>
				{/if}
				{#if campaign.status === CampaignStatus.RUNNING || campaign.status === CampaignStatus.SCHEDULED}
					<Button
						variant="outline"
						onclick={pauseCampaign}
						disabled={isActioning || deleteAction.isLoading || saveAction.isLoading}
					>
						{#if isActioning}
							<Spinner size="sm" class="mr-2" />
						{:else}
							<Pause class="mr-2 h-4 w-4" />
						{/if}
						{m.campaigns_actions_pause()}
					</Button>
				{/if}
				{#if campaign.status !== CampaignStatus.COMPLETED && campaign.status !== CampaignStatus.STOPPED}
					<Button
						variant="outline"
						onclick={stopCampaign}
						disabled={isActioning || deleteAction.isLoading || saveAction.isLoading}
					>
						<Square class="mr-2 h-4 w-4" />
						{m.campaigns_actions_stop()}
					</Button>
				{/if}
				{#if campaign.status === CampaignStatus.COMPLETED || campaign.status === CampaignStatus.STOPPED}
					<Button
						variant="outline"
						onclick={rerunCampaign}
						disabled={rerunAction.isLoading || cloneAction.isLoading || deleteAction.isLoading}
					>
						{#if rerunAction.isLoading}
							<Spinner size="sm" class="mr-2" />
						{:else}
							<RefreshCw class="mr-2 h-4 w-4" />
						{/if}
						{m.campaigns_rerun()}
					</Button>
					<Button
						variant="outline"
						onclick={handleClone}
						disabled={cloneAction.isLoading || rerunAction.isLoading || deleteAction.isLoading}
					>
						{#if cloneAction.isLoading}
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
		{#if campaign}
			<form onsubmit={handleSubmit} novalidate class="space-y-6">
				<!-- Stats Cards -->
				<div class="grid gap-4 @xl:grid-cols-2 @4xl:grid-cols-4">
					<StatCard title={m.campaigns_stats_totalcontacts()} icon={Users}>
						{#snippet value()}{stats?.total_contacts ?? 0}{/snippet}
					</StatCard>
					<StatCard title={m.campaigns_stats_completed()} icon={CircleCheck}>
						{#snippet value()}{stats?.completed_calls ?? 0}{/snippet}
					</StatCard>
					<StatCard title={m.campaigns_stats_successful()} icon={ChartColumn}>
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
					disabled={!canEdit || saveAction.isLoading}
				/>

				<!-- Actions -->
				<div class="flex items-center justify-between">
					<div class="flex gap-4">
						{#if canEdit}
							<Button type="submit" disabled={saveAction.isLoading || deleteAction.isLoading || isActioning}>
								{#if saveAction.isLoading}
									<Spinner />
								{/if}
								{m.assistants_savechanges()}
							</Button>
						{/if}
						<Button
							variant="outline"
							href="/dashboard/campaigns"
							disabled={saveAction.isLoading || deleteAction.isLoading}
						>
							{m.common_cancel()}
						</Button>
					</div>
					{#if campaign.status === CampaignStatus.DRAFT || campaign.status === CampaignStatus.COMPLETED || campaign.status === CampaignStatus.STOPPED}
						<Button
							variant="destructive"
							onclick={deleteCampaign}
							disabled={saveAction.isLoading || deleteAction.isLoading || isActioning}
						>
							{#if deleteAction.isLoading}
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
		{#if callsLoad.isLoading}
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
				<div class="grid grid-cols-1 gap-3">
					{#each sortedCalls as call (call.id)}
						<a href="/dashboard/calls/{call.id}" class="block">
							<Card class="hover:bg-muted/50 transition-colors">
								<CardContent class="p-4">
									<div class="flex items-start justify-between gap-3">
										<div class="min-w-0 flex-1">
											<p class="truncate font-medium">{call.called_number}</p>
											<div class="text-muted-foreground mt-1 flex flex-wrap items-center gap-2 text-sm">
												<span>{formatDuration(call.duration)}</span>
												{#if typeof call.billed_cost === 'number'}<span
														>• {callCostLabel(call.billed_cost, call.currency)}</span
													>{/if}
											</div>
											<p class="text-muted-foreground mt-1 text-xs">
												{formatDate(call.created_at)}
											</p>
										</div>
										<StatusBadge kind="call" status={call.status} />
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
									<TableCell>{callCostLabel(call.billed_cost, call.currency)}</TableCell>
									<TableCell>
										<StatusBadge kind="call" status={call.status} />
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
					isLoading={callsLoad.isLoading}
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

<ConfirmDialog
	bind:open={consentGate.open}
	title={m.campaigns_attest_title()}
	description={m.campaigns_attest_description()}
	confirmLabel={m.campaigns_attest_confirm()}
	confirmVariant="default"
	loading={confirmConsent.isLoading}
	confirmDisabled={!consentGate.accepted}
	onConfirm={() => void confirmConsent.run()}
>
	{#if consentGate.note}
		<p class="text-muted-foreground mb-3 text-sm">{consentGate.note}</p>
	{/if}
	<CheckboxRow bind:checked={consentGate.accepted}>{m.campaigns_attest_checkbox()}</CheckboxRow>
	<div class="mt-3 space-y-1.5">
		<p class="text-muted-foreground text-xs">{m.campaigns_attest_purpose_label()}</p>
		<SegmentedControl
			segments={SELF_SERVE_CALL_PURPOSES.map((id) => ({ id, label: purposeLabels[id] }))}
			value={callPurpose}
			onchange={(id) => (callPurpose = id as SelfServeCallPurpose)}
		/>
		<p class="text-muted-foreground text-xs">{purposeHint}</p>
	</div>
</ConfirmDialog>

<!-- Delete Campaign Confirmation Dialog -->
<ConfirmDialog
	bind:open={showDeleteDialog}
	title={m.campaigns_confirmdelete()}
	description={m.campaigns_confirmdelete()}
	loading={deleteAction.isLoading}
	onConfirm={confirmDeleteCampaign}
/>
