<script lang="ts">
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	import { journalStatus, callCostLabel } from '#lib/i18n/lookups-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import DashboardPageMeta from '#lib/components/DashboardPageMeta.svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { untrack } from 'svelte';
	import { removedAssistantIds } from '#lib/stores/optimistic.svelte.js';
	import {
		cloneAssistant,
		deleteAssistant,
		getAnalyticsSummary,
		getCallsAnalytics,
		listAssistantCalls,
		updateAssistant
	} from '#lib/api/generated/index.js';
	import type { AssistantResponse as Assistant, AssistantUpdate, BuiltinToolEnum } from '#lib/api/generated/index.js';

	import { toast } from 'svelte-sonner';
	import { Button } from '#lib/components/ui/button/index.js';
	import { LoadError } from '#lib/components/ui/load-error/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { SectionEmpty } from '#lib/components/ui/empty-state/index.js';
	import { Card, CardContent, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import { StatusBadge } from '#lib/components/ui/status-badge/index.js';
	import { StatCard, StatCardSkeleton } from '#lib/components/ui/stat-card/index.js';
	import {
		Table,
		TableBody,
		TableCell,
		TableHeader,
		TableRow,
		SortableTableHead
	} from '#lib/components/ui/table/index.js';
	import { CallChart } from '#lib/components/ui/chart/index.js';
	import { SentimentBreakdown } from '#lib/components/ui/sentiment-breakdown/index.js';
	import { AssistantForm } from '#lib/components/assistant-form/index.js';
	import { AssistantTestCard } from '#lib/components/assistant-test-card/index.js';
	import { LearningJournal } from '#lib/components/assistant-learning/index.js';
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import { Alert } from '#lib/components/ui/alert/index.js';
	import { PageHeader } from '#lib/components/ui/page-header/index.js';
	import { TabNavigation } from '#lib/components/ui/tab-navigation/index.js';
	import { SegmentedControl } from '#lib/components/ui/segmented-control/index.js';
	import { SectionHeader } from '#lib/components/ui/section-header/index.js';
	import { AvatarUpload } from '#lib/components/ui/avatar/index.js';
	import {
		AudioLines,
		Copy,
		Send,
		Inbox,
		Eye,
		User,
		ChartColumn,
		History,
		Phone,
		CircleCheck,
		Clock,
		Smile
	} from '@lucide/svelte';
	import {
		STATUS_PRIORITY,
		CallDirection,
		FirstMessageMode,
		DEFAULT_VOICE,
		coerceVoice,
		PERIOD_DAYS,
		PERIOD_GRANULARITY,
		type DashboardPeriod,
		type VoiceType
	} from '#lib/constants.js';
	import {
		DEFAULT_AMPLUA,
		defaultAmpluaForVoice,
		isAmpluaCompatible,
		type YandexAmpluaType
	} from '#lib/data/voice-amplua.js';
	import {
		applySortDirection,
		callCounterparty,
		compareNullableNumbers,
		formatCostMinor,
		formatDate,
		formatDuration,
		formatNumber,
		getErrorMessage,
		parseUTCDate,
		todayLocalISO,
		toggleSort,
		type SortDirection
	} from '#lib/utils/index.js';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { trackUnsaved } from '#lib/stores/unsaved-changes.svelte.js';

	let { data } = $props();

	type Tab = 'config' | 'learning' | 'analytics';
	type CallSortColumn = 'direction' | 'number' | 'duration' | 'cost' | 'status' | 'date';
	let activeTab: Tab = $state('config');
	let showAdvanced = $state(false);
	let learningOpened = $state(false);
	let assistant: Assistant | null = $derived(data.assistant);
	const assistantHasConnections = $derived(
		(assistant?.enabled_integration_connection_ids?.length ?? 0) > 0 ||
			(assistant?.enabled_mcp_connection_ids?.length ?? 0) > 0
	);

	let requestedPeriod: DashboardPeriod = $state('week');
	const assistantCallsPageSize = 10;

	const analyticsFetch = createResource(
		async (signal) => {
			const id = page.params.id;
			if (!id) return;
			const period = requestedPeriod;
			const endDate = todayLocalISO();
			const startDate = todayLocalISO(PERIOD_DAYS[period]);

			const [summaryRes, callsRes, assistantCallsRes] = await Promise.all([
				getAnalyticsSummary({
					query: { assistant_id: id, start_date: startDate, end_date: endDate },
					signal,
					throwOnError: true
				}),
				getCallsAnalytics({
					query: {
						assistant_id: id,
						start_date: startDate,
						end_date: endDate,
						granularity: PERIOD_GRANULARITY[period]
					},
					signal,
					throwOnError: true
				}),
				listAssistantCalls({
					path: { assistant_id: id },
					query: { page: 1, page_size: assistantCallsPageSize },
					signal,
					throwOnError: true
				})
			]);

			return { period, summary: summaryRes, chart: callsRes, calls: assistantCallsRes };
		},
		{ onError: () => m.errors_loadingdata(), toast: true }
	);

	const chartPeriod = $derived(analyticsFetch.data?.period ?? 'week');
	const chartGranularity = $derived(PERIOD_GRANULARITY[chartPeriod]);
	const analyticsSummary = $derived(analyticsFetch.data?.summary);
	const analyticsCallsData = $derived(analyticsFetch.data?.chart);
	const assistantCalls = $derived(analyticsFetch.data?.calls.items ?? []);
	const assistantCallsTotal = $derived(analyticsFetch.data?.calls.total ?? 0);

	async function updateChartPeriod(period: DashboardPeriod) {
		if (period === chartPeriod && !analyticsFetch.isLoading) return;
		requestedPeriod = period;
		await analyticsFetch.run();
	}

	const successRateTone = $derived.by(() => {
		if (!analyticsSummary || analyticsSummary.total_calls === 0) return 'text-muted-foreground';
		if (analyticsSummary.success_rate >= 90) return 'text-success-700';
		if (analyticsSummary.success_rate >= 70) return 'text-warning-700';
		return 'text-error-700';
	});

	function getSentimentLabel(sentiment: {
		positive: number;
		neutral: number;
		negative: number;
		total: number;
	}): string {
		if (sentiment.total === 0) return '-';
		const positivePercent = Math.round((sentiment.positive / sentiment.total) * 100);
		const negativePercent = Math.round((sentiment.negative / sentiment.total) * 100);
		if (positivePercent >= 70) return m.assistants_analytics_mostlypositive();
		if (negativePercent >= 30) return m.assistants_analytics_needsattention();
		return m.assistants_analytics_mixed();
	}

	let callSortColumn = $state<CallSortColumn>('date');
	let callSortDirection = $state<SortDirection>('desc');

	function handleCallSort(column: CallSortColumn) {
		const result = toggleSort(callSortColumn, callSortDirection, column, ['date']);
		callSortColumn = result.column;
		callSortDirection = result.direction;
	}

	const sortedAssistantCalls = $derived.by(() => {
		return [...assistantCalls].sort((a, b) => {
			let comparison = 0;
			switch (callSortColumn) {
				case 'direction':
					comparison = a.direction.localeCompare(b.direction);
					break;
				case 'number':
					comparison = callCounterparty(a).localeCompare(callCounterparty(b));
					break;
				case 'date':
					comparison = parseUTCDate(a.created_at).getTime() - parseUTCDate(b.created_at).getTime();
					break;
				case 'duration':
					return compareNullableNumbers(a.duration, b.duration, callSortDirection);
				case 'cost':
					return compareNullableNumbers(a.billed_cost, b.billed_cost, callSortDirection);
				case 'status':
					comparison = (STATUS_PRIORITY[a.status] || 99) - (STATUS_PRIORITY[b.status] || 99);
					break;
			}
			return applySortDirection(comparison, callSortDirection);
		});
	});

	let name = $state('');
	let description = $state('');
	let systemPrompt = $state('');
	let voice = $state<VoiceType>(DEFAULT_VOICE);
	let amplua = $state<YandexAmpluaType>(DEFAULT_AMPLUA);
	let sendFirstMessage = $state(true);
	let firstMessage = $state('');
	let enabledBuiltinTools = $state<BuiltinToolEnum[]>([]);
	let recordingEnabled = $state(true);
	let recordingConsentMessage = $state('');
	let transcriptEmails = $state<string[]>([]);
	let transcriptEmailDraft = $state('');
	let forwardPhoneNumber = $state('');
	let selfImproveEnabled = $state(false);
	let selectedKnowledgeDocIds = $state<string[]>([]);
	let selectedIntegrationConnectionIds = $state<string[] | null>(null);
	let selectedMcpConnectionIds = $state<string[] | null>(null);
	let error = $state('');

	let showTestPanel = $state(false);

	let assistantFormRef = $state<AssistantForm>();

	interface FormSnapshot {
		name: string;
		description: string;
		systemPrompt: string;
		voice: string;
		amplua: YandexAmpluaType;
		sendFirstMessage: boolean;
		firstMessage: string;
		enabledBuiltinTools: string[];
		recordingEnabled: boolean;
		recordingConsentMessage: string;
		transcriptEmails: string[];
		transcriptEmailDraft: string;
		forwardPhoneNumber: string;
		selfImproveEnabled: boolean;
		selectedKnowledgeDocIds: string[];
		selectedIntegrationConnectionIds: string[] | null;
		selectedMcpConnectionIds: string[] | null;
	}

	function takeSnapshot(): FormSnapshot {
		return {
			name,
			description,
			systemPrompt,
			voice,
			amplua,
			sendFirstMessage,
			firstMessage,
			enabledBuiltinTools: [...enabledBuiltinTools],
			recordingEnabled,
			recordingConsentMessage,
			transcriptEmails: [...transcriptEmails],
			transcriptEmailDraft,
			forwardPhoneNumber,
			selfImproveEnabled,
			selectedKnowledgeDocIds: [...selectedKnowledgeDocIds],
			selectedIntegrationConnectionIds:
				selectedIntegrationConnectionIds === null ? null : [...selectedIntegrationConnectionIds],
			selectedMcpConnectionIds: selectedMcpConnectionIds === null ? null : [...selectedMcpConnectionIds]
		};
	}

	const unsavedTracker = trackUnsaved('assistant', takeSnapshot);

	let showDeleteDialog = $state(false);

	function populateForm(assistantData: Assistant) {
		assistant = assistantData;

		name = assistantData.name;
		description = assistantData.description || '';
		systemPrompt = assistantData.system_prompt;
		voice = coerceVoice(assistantData.voice);
		amplua = isAmpluaCompatible(voice, assistantData.amplua) ? assistantData.amplua : defaultAmpluaForVoice(voice);
		sendFirstMessage = assistantData.first_message_mode === FirstMessageMode.ASSISTANT_SPEAKS_FIRST;
		firstMessage = assistantData.first_message || '';
		enabledBuiltinTools = assistantData.enabled_builtin_tools || [];
		recordingEnabled = assistantData.recording_enabled ?? true;
		recordingConsentMessage = assistantData.recording_consent_message || '';
		transcriptEmails = assistantData.transcript_email_recipients ?? [];
		transcriptEmailDraft = '';
		forwardPhoneNumber = assistantData.forward_phone_number || '';
		selfImproveEnabled = assistantData.self_improve_enabled ?? false;
		selectedKnowledgeDocIds = (assistantData.knowledge_documents ?? []).map((doc) => doc.id);
		selectedIntegrationConnectionIds = assistantData.enabled_integration_connection_ids ?? null;
		selectedMcpConnectionIds = assistantData.enabled_mcp_connection_ids ?? null;

		queueMicrotask(() => {
			unsavedTracker.capture();
		});
	}

	const saveAction = createResource(
		async () => {
			const id = page.params.id;
			if (!id) {
				error = m.errors_assistantnotfound();
				return;
			}

			const payload: AssistantUpdate = {
				name,
				description: description || null,
				system_prompt: systemPrompt,
				voice,
				amplua,
				first_message_mode: sendFirstMessage
					? FirstMessageMode.ASSISTANT_SPEAKS_FIRST
					: FirstMessageMode.USER_SPEAKS_FIRST,
				first_message: firstMessage || null,
				enabled_builtin_tools: enabledBuiltinTools,
				recording_enabled: recordingEnabled,
				recording_consent_message: recordingConsentMessage || null,
				transcript_email_recipients: transcriptEmails,
				forward_phone_number: forwardPhoneNumber || null,
				self_improve_enabled: selfImproveEnabled,
				knowledge_document_ids: selectedKnowledgeDocIds,
				enabled_integration_connection_ids: selectedIntegrationConnectionIds,
				enabled_mcp_connection_ids: selectedMcpConnectionIds
			};

			assistant = await updateAssistant({ path: { assistant_id: id }, body: payload, throwOnError: true });

			unsavedTracker.capture();
			toast.success(m.toasts_assistantupdated());
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtoupdate()), toast: true }
	);

	const deleteAction = createResource(
		async () => {
			const id = page.params.id;
			if (!id) {
				toast.error(m.errors_assistantnotfound());
				return;
			}
			removedAssistantIds.add(id);
			unsavedTracker.release();
			showDeleteDialog = false;
			goto('/dashboard/assistants');
			try {
				await deleteAssistant({ path: { assistant_id: id }, throwOnError: true });
				toast.success(m.toasts_assistantdeleted());
			} catch (err) {
				removedAssistantIds.delete(id);
				toast.error(getErrorMessage(err, m.errors_failedtodelete()));
			}
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtodelete()) }
	);

	const cloneAction = createResource(
		async () => {
			const id = page.params.id;
			if (!id) {
				toast.error(m.errors_assistantnotfound());
				return;
			}
			const cloned = await cloneAssistant({ path: { assistant_id: id }, throwOnError: true });
			unsavedTracker.release();
			toast.success(m.toasts_assistantcloned());
			goto(`/dashboard/assistants/${cloned.id}`);
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtoclone()), toast: true }
	);

	$effect(() => {
		if (deleteAction.error) toast.error(deleteAction.error);
	});

	const isActioning = $derived(saveAction.isLoading || deleteAction.isLoading || cloneAction.isLoading);

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();
		error = '';
		const isValid = await assistantFormRef?.validate();
		if (!isValid) return;
		await saveAction.run();
	}

	function handleDelete() {
		showDeleteDialog = true;
	}
	function confirmDelete() {
		void deleteAction.run();
	}
	function handleClone() {
		void cloneAction.run();
	}

	function switchTab(tab: Tab) {
		activeTab = tab;
		if (tab === 'learning') {
			learningOpened = true;
		}
		if (tab === 'analytics' && !analyticsSummary) {
			void analyticsFetch.run();
		}
	}

	let loadedAssistantId: string | undefined;
	$effect(() => {
		const a = data.assistant;
		if (!a || a.id === loadedAssistantId) return;
		loadedAssistantId = a.id;
		untrack(() => {
			analyticsFetch.reset();
			requestedPeriod = 'week';
			activeTab = 'config';
			learningOpened = false;
			showAdvanced = false;
			populateForm(a);
		});
	});
</script>

<DashboardPageMeta title={assistant?.name ?? m.assistants_title()} />

<div class="space-y-6">
	<PageHeader backHref="/dashboard/assistants" title={assistant?.name ?? m.assistants_profile()}>
		{#snippet actions()}
			{#if assistant}
				<Button onclick={() => (showTestPanel = !showTestPanel)} aria-expanded={showTestPanel} disabled={isActioning}>
					{#if showTestPanel}
						{m.common_close()}
					{:else}
						<AudioLines class="h-4 w-4" />
						{m.try_conversation()}
					{/if}
				</Button>
				<Button variant="outline" onclick={handleClone} disabled={isActioning}>
					{#if cloneAction.isLoading}
						<Spinner />
					{:else}
						<Copy />
					{/if}
					{m.common_duplicate()}
				</Button>
			{/if}
		{/snippet}
	</PageHeader>

	{#if showTestPanel}
		<AssistantTestCard
			assistantId={page.params.id!}
			hasConnectedSystems={assistantHasConnections}
			onclose={() => (showTestPanel = false)}
		/>
	{/if}

	<TabNavigation
		tabs={[
			{ id: 'config', label: m.assistants_tabs_configuration(), icon: User },
			{ id: 'learning', label: m.assistants_tabs_learning(), icon: History },
			{ id: 'analytics', label: m.assistants_tabs_analytics(), icon: ChartColumn }
		]}
		{activeTab}
		onTabChange={(tab) => switchTab(tab as Tab)}
	/>

	{#if error}
		<Alert variant="error">{error}</Alert>
	{/if}

	{#key assistant?.id}
		{#if deleteAction.isLoading || cloneAction.isLoading}
			<div hidden={activeTab !== 'config'} class="space-y-6">
				{#each Array.from({ length: 4 }) as _, i (i)}
					<Card>
						<CardHeader>
							<div class="skeleton-shimmer h-6 w-32 rounded-sm"></div>
							<div class="skeleton-shimmer mt-1.5 h-4 w-48 rounded-sm"></div>
						</CardHeader>
						<CardContent class="space-y-4">
							<div class="grid gap-4 @2xl:grid-cols-2">
								<div class="space-y-2">
									<div class="skeleton-shimmer h-4 w-16 rounded-sm"></div>
									<div class="skeleton-shimmer h-10 w-full rounded-full"></div>
								</div>
								<div class="space-y-2">
									<div class="skeleton-shimmer h-4 w-20 rounded-sm"></div>
									<div class="skeleton-shimmer h-10 w-full rounded-full"></div>
								</div>
							</div>
						</CardContent>
					</Card>
				{/each}
				<div class="flex gap-4">
					<div class="skeleton-shimmer h-10 w-32 rounded-full"></div>
					<div class="skeleton-shimmer h-10 w-24 rounded-full"></div>
				</div>
			</div>
		{:else if assistant}
			<form hidden={activeTab !== 'config'} onsubmit={handleSubmit} novalidate class="space-y-6">
				{#snippet profileSlot()}
					{#if assistant}
						<AvatarUpload
							{assistant}
							onchange={(updated) => {
								assistant = updated;
							}}
						/>
					{/if}
				{/snippet}

				<AssistantForm
					bind:this={assistantFormRef}
					bind:showAdvanced
					bind:name
					bind:description
					bind:systemPrompt
					bind:voice
					bind:amplua
					bind:sendFirstMessage
					bind:firstMessage
					bind:enabledBuiltinTools
					bind:recordingEnabled
					bind:recordingConsentMessage
					bind:transcriptEmails
					bind:transcriptEmailDraft
					bind:forwardPhoneNumber
					bind:selectedKnowledgeDocIds
					bind:selfImproveEnabled
					bind:selectedIntegrationConnectionIds
					bind:selectedMcpConnectionIds
					selectedRoleKey={assistant?.role_type}
					disabled={saveAction.isLoading || activeTab !== 'config'}
					hiredAtLabel={assistant
						? m.assistants_detail_hired({ date: formatDate(assistant.created_at, 'date') })
						: undefined}
					{profileSlot}
				/>

				<ActionGroup layout="stack" class="gap-3 sm:justify-between">
					<ActionGroup layout="stack">
						<Button type="submit" disabled={saveAction.isLoading || deleteAction.isLoading}>
							{#if saveAction.isLoading}
								<Spinner />
							{/if}
							{m.assistants_savechanges()}
						</Button>
						<Button
							variant="outline"
							href="/dashboard/assistants"
							disabled={saveAction.isLoading || deleteAction.isLoading}
						>
							{m.common_cancel()}
						</Button>
					</ActionGroup>
					<Button
						variant="outline"
						class="text-muted-foreground hover:text-destructive focus-visible:text-destructive focus-visible:ring-destructive"
						onclick={handleDelete}
						disabled={saveAction.isLoading || deleteAction.isLoading}
					>
						{#if deleteAction.isLoading}
							<Spinner class="mr-2" />
						{/if}
						{m.assistants_deleteassistant()}
					</Button>
				</ActionGroup>
			</form>
		{/if}
	{/key}

	{#if learningOpened && page.params.id}
		<div class={activeTab === 'learning' ? '' : 'hidden'}>
			<LearningJournal
				assistantId={page.params.id}
				{selfImproveEnabled}
				onenable={() => {
					showAdvanced = true;
					switchTab('config');
				}}
			/>
		</div>
	{/if}

	{#if activeTab === 'analytics'}
		{#if analyticsFetch.isLoading && !analyticsSummary}
			<div class="space-y-6">
				<div class="grid gap-4 @xl:grid-cols-2 @4xl:grid-cols-4">
					{#each Array.from({ length: 4 }) as _, i (i)}
						<StatCardSkeleton />
					{/each}
				</div>
				<Card>
					<CardContent class="p-6">
						<div class="skeleton-shimmer h-64 rounded-sm"></div>
					</CardContent>
				</Card>
			</div>
		{:else if analyticsSummary}
			{@const summary = analyticsSummary}
			<div class="space-y-6" aria-busy={analyticsFetch.isLoading}>
				<SectionHeader title={m.assistants_analytics_title()}>
					<SegmentedControl
						segments={[
							{ id: 'week', label: m.dashboard_period_week() },
							{ id: 'month', label: m.dashboard_period_month() },
							{ id: 'quarter', label: m.dashboard_period_quarter() },
							{ id: 'year', label: m.dashboard_period_year() }
						]}
						value={chartPeriod}
						onchange={(id) => updateChartPeriod(id as DashboardPeriod)}
						disabled={analyticsFetch.isPending}
					/>
				</SectionHeader>

				<div class="grid gap-4 @xl:grid-cols-2 @4xl:grid-cols-4">
					<StatCard title={m.dashboard_totalcalls()} icon={Phone}>
						{#snippet value()}{summary.total_calls}{/snippet}
						{#snippet subtitle()}<p class="text-muted-foreground text-xs">
								{m.dashboard_completed_count({ count: summary.completed_calls })}
							</p>{/snippet}
					</StatCard>
					<StatCard title={m.dashboard_completed_share()} icon={CircleCheck}>
						{#snippet value()}<span class={successRateTone}
								>{summary.total_calls === 0 ? '-' : `${formatNumber(summary.success_rate, 1)}%`}</span
							>{/snippet}
						{#snippet subtitle()}<p class="text-muted-foreground text-xs">
								{m.dashboard_error_count({ count: summary.error_calls })}
							</p>{/snippet}
					</StatCard>
					<StatCard title={m.dashboard_totalduration()} icon={Clock}>
						{#snippet value()}{formatDuration(summary.total_duration)}{/snippet}
						{#snippet subtitle()}<p class="text-muted-foreground text-xs">
								{m.assistants_analytics_avgduration()}: {formatDuration(Math.round(summary.avg_duration))}
							</p>{/snippet}
					</StatCard>
					<StatCard title={m.assistants_analytics_sentiment()} icon={Smile}>
						{#snippet value()}{getSentimentLabel(summary.sentiment)}{/snippet}
						{#snippet subtitle()}<p class="text-muted-foreground text-xs">
								{m.dashboard_sentimentanalyzed({ count: summary.sentiment.total })}
							</p>{/snippet}
					</StatCard>
				</div>

				{#if analyticsCallsData}
					<Card>
						<CardHeader>
							<CardTitle>{m.assistants_analytics_callvolume()}</CardTitle>
						</CardHeader>
						<CardContent>
							<CallChart data={analyticsCallsData.items} granularity={chartGranularity} />
						</CardContent>
					</Card>
				{/if}

				<div class="grid gap-4 @2xl:grid-cols-2">
					<Card>
						<CardHeader>
							<CardTitle>{m.assistants_analytics_costsummary()}</CardTitle>
						</CardHeader>
						<CardContent>
							<div class="grid gap-4 @xl:grid-cols-2">
								<div>
									<div class="text-muted-foreground text-sm">{m.dashboard_totalcost()}</div>
									<div class="text-2xl font-bold tabular-nums">
										{formatCostMinor(analyticsSummary.total_cost, analyticsSummary.currency)}
									</div>
								</div>
								<div>
									<div class="text-muted-foreground text-sm">{m.assistants_analytics_avgcostpercall()}</div>
									<div class="text-2xl font-bold tabular-nums">
										{formatCostMinor(analyticsSummary.avg_cost, analyticsSummary.currency)}
									</div>
								</div>
							</div>
						</CardContent>
					</Card>

					<SentimentBreakdown sentiment={analyticsSummary.sentiment} />
				</div>

				<Card>
					<CardHeader class="flex flex-row items-center justify-between gap-4">
						<div class="min-w-0 flex-1 space-y-1.5">
							<CardTitle>{m.assistants_analytics_recentcalls()}</CardTitle>
						</div>
						{#if assistantCallsTotal > assistantCallsPageSize}
							<Button variant="outline" size="sm" href={`/dashboard/calls?assistant_id=${page.params.id}`}>
								{m.common_viewall()}
							</Button>
						{/if}
					</CardHeader>
					<CardContent>
						{#if assistantCalls.length === 0}
							<SectionEmpty icon={Phone} title={m.assistants_analytics_recentcallsempty()} />
						{:else}
							<div class="md:hidden">
								<div class="grid grid-cols-1 gap-3">
									{#each assistantCalls as call (call.id)}
										<Card>
											<CardContent class="p-4">
												<div class="flex items-start justify-between gap-3">
													<div class="min-w-0 flex-1">
														<div class="mb-1 flex items-center gap-2">
															{#if call.direction === CallDirection.OUTGOING}
																<Send class="text-success-700 h-4 w-4 shrink-0" />
															{:else}
																<Inbox class="text-info-700 h-4 w-4 shrink-0" />
															{/if}
															<p class="truncate font-medium">{callCounterparty(call)}</p>
														</div>
														<div class="text-muted-foreground flex flex-wrap items-center gap-2 text-sm">
															<span>{formatDuration(call.duration)}</span>
															{#if typeof call.billed_cost === 'number'}<span
																	>• {callCostLabel(call.billed_cost, call.currency)}</span
																>{/if}
														</div>
														<p class="text-muted-foreground mt-1 text-xs">
															{formatDate(call.created_at)}
														</p>
													</div>
													<div class="flex flex-col items-end gap-2">
														<StatusBadge kind="call" status={journalStatus(call)} />
														<Button variant="outline" size="sm" href={`/dashboard/calls/${call.id}`} class="gap-1.5">
															<Eye class="h-3.5 w-3.5" />
															{m.common_view()}
														</Button>
													</div>
												</div>
											</CardContent>
										</Card>
									{/each}
								</div>
							</div>

							<div class="hidden md:block">
								<div class="overflow-x-auto">
									<Table>
										<TableHeader>
											<TableRow>
												<SortableTableHead
													column="direction"
													label={m.calls_table_direction()}
													sortColumn={callSortColumn}
													sortDirection={callSortDirection}
													ontoggle={handleCallSort}
												/>
												<SortableTableHead
													column="number"
													label={m.calls_table_number()}
													sortColumn={callSortColumn}
													sortDirection={callSortDirection}
													ontoggle={handleCallSort}
												/>
												<SortableTableHead
													column="duration"
													label={m.calls_table_duration()}
													sortColumn={callSortColumn}
													sortDirection={callSortDirection}
													ontoggle={handleCallSort}
												/>
												<SortableTableHead
													column="cost"
													label={m.calls_details_cost()}
													sortColumn={callSortColumn}
													sortDirection={callSortDirection}
													ontoggle={handleCallSort}
												/>
												<SortableTableHead
													column="status"
													label={m.calls_table_status()}
													sortColumn={callSortColumn}
													sortDirection={callSortDirection}
													ontoggle={handleCallSort}
												/>
												<SortableTableHead
													column="date"
													label={m.calls_table_created()}
													sortColumn={callSortColumn}
													sortDirection={callSortDirection}
													ontoggle={handleCallSort}
												/>
											</TableRow>
										</TableHeader>
										<TableBody>
											{#each sortedAssistantCalls as call (call.id)}
												<TableRow
													class="cursor-pointer"
													onclick={() => goto(`/dashboard/calls/${call.id}`)}
													role="button"
													tabindex={0}
													onkeydown={(e) => e.key === 'Enter' && goto(`/dashboard/calls/${call.id}`)}
												>
													<TableCell>
														<div class="flex items-center gap-2">
															{#if call.direction === CallDirection.OUTGOING}
																<Send class="text-success-700 h-4 w-4" />
																<span>{m.calls_direction_outgoing()}</span>
															{:else}
																<Inbox class="text-info-700 h-4 w-4" />
																<span>{m.calls_direction_incoming()}</span>
															{/if}
														</div>
													</TableCell>
													<TableCell>
														<span class="font-medium">{callCounterparty(call)}</span>
													</TableCell>
													<TableCell>{formatDuration(call.duration)}</TableCell>
													<TableCell>{callCostLabel(call.billed_cost, call.currency)}</TableCell>
													<TableCell>
														<StatusBadge kind="call" status={journalStatus(call)} />
													</TableCell>
													<TableCell>
														<span class="text-muted-foreground text-sm">{formatDate(call.created_at)}</span>
													</TableCell>
												</TableRow>
											{/each}
										</TableBody>
									</Table>
								</div>
							</div>
						{/if}
					</CardContent>
				</Card>
			</div>
		{:else if analyticsFetch.error}
			<LoadError message={analyticsFetch.error} onRetry={() => void analyticsFetch.run()} />
		{:else}
			<Card>
				<CardContent class="p-6 text-center">
					<p class="text-muted-foreground">{m.assistants_analytics_nodata()}</p>
				</CardContent>
			</Card>
		{/if}
	{/if}
</div>

<ConfirmDialog
	bind:open={showDeleteDialog}
	title={m.assistants_deleteassistanttitle()}
	description={m.assistants_confirmdelete()}
	loading={deleteAction.isLoading}
	onConfirm={confirmDelete}
/>
