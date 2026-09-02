<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	import { callCostLabel } from '$lib/i18n/lookups-dashboard';
	const m = { ...mShared, ...mDashboard };
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { tick, untrack } from 'svelte';
	import { removedAssistantIds } from '$lib/stores/optimistic.svelte';
	import {
		cloneAssistant,
		deleteAssistant,
		getAnalyticsSummary,
		getCallsAnalytics,
		listAssistantCalls,
		listAssistantGuidelines,
		updateAssistant
	} from '$lib/api/generated';
	import type {
		AssistantResponse as Assistant,
		AssistantUpdate,
		CallSummaryResponse as Call,
		AnalyticsSummary,
		AnalyticsCallsResponse,
		AssistantGuidelineResponse,
		AssistantGuidelineStatusEnum,
		BuiltinToolEnum
	} from '$lib/api/generated';

	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { StatusBadge } from '$lib/components/ui/status-badge';
	import { Badge } from '$lib/components/ui/badge';
	import { EmptyState } from '$lib/components/ui/empty-state';
	import { Table, TableBody, TableCell, TableHeader, TableRow, SortableTableHead } from '$lib/components/ui/table';
	import { CallChart } from '$lib/components/ui/chart';
	import { SentimentBreakdown } from '$lib/components/ui/sentiment-breakdown';
	import { AssistantForm } from '$lib/components/assistant-form';
	import { AssistantTestCard } from '$lib/components/assistant-test-card';
	import { ConfirmDialog } from '$lib/components/ui/confirm-dialog';
	import { Alert } from '$lib/components/ui/alert';
	import { PageHeader } from '$lib/components/ui/page-header';
	import { Pagination } from '$lib/components/ui/pagination';
	import { TabNavigation } from '$lib/components/ui/tab-navigation';
	import { SegmentedControl } from '$lib/components/ui/segmented-control';
	import { AvatarUpload } from '$lib/components/ui/avatar';
	import { FlaskConical, Copy, Send, Inbox, Eye, User, ChartColumn, History, PhoneCall, Quote } from 'lucide-svelte';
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
	} from '$lib/constants';
	import {
		DEFAULT_AMPLUA,
		defaultAmpluaForVoice,
		isAmpluaCompatible,
		type YandexAmpluaType
	} from '$lib/data/voice-amplua';
	import {
		formatCostMinor,
		formatDate,
		todayLocalISO,
		formatDuration,
		formatNumber,
		getErrorMessage,
		parseUTCDate,
		toggleSort,
		type SortDirection
	} from '$lib/utils';
	import { createResource } from '$lib/utils/resource.svelte';
	import { trackUnsaved } from '$lib/stores/unsaved-changes.svelte';

	let { data } = $props();

	type Tab = 'config' | 'learning' | 'analytics';
	type CallSortColumn = 'direction' | 'number' | 'duration' | 'cost' | 'status' | 'date';
	let activeTab: Tab = $state('config');
	let assistant: Assistant | null = $derived(data.assistant);
	const assistantHasConnections = $derived(
		(assistant?.enabled_integration_connection_ids?.length ?? 0) > 0 ||
			(assistant?.enabled_mcp_connection_ids?.length ?? 0) > 0
	);

	// Analytics state
	let analyticsSummary: AnalyticsSummary | null = $state(null);
	let analyticsCallsData: AnalyticsCallsResponse | null = $state(null);
	let assistantCalls: Call[] = $state([]);
	let assistantCallsTotal = $state(0);
	let chartPeriod: DashboardPeriod = $state('week');
	let chartGranularity = $derived(PERIOD_GRANULARITY[chartPeriod]);
	const assistantCallsPageSize = 10;
	let learningGuidelines: AssistantGuidelineResponse[] = $state([]);
	let learningTotal = $state(0);
	let learningLoaded = $state(false);
	let learningPage = $state(1);
	let pendingLearningPage = $state(1);
	let learningSection = $state<HTMLDivElement>();
	const learningPageSize = 20;
	const learningTotalPages = $derived(Math.max(1, Math.ceil(learningTotal / learningPageSize)));

	const analyticsFetch = createResource(
		async () => {
			const id = page.params.id;
			if (!id) return;
			const requested = chartPeriod;
			const endDate = todayLocalISO();
			const startDate = todayLocalISO(PERIOD_DAYS[requested]);

			const [summaryRes, callsRes, assistantCallsRes] = await Promise.all([
				getAnalyticsSummary({
					query: { assistant_id: id, start_date: startDate, end_date: endDate },
					throwOnError: true
				}),
				getCallsAnalytics({
					query: { assistant_id: id, start_date: startDate, end_date: endDate, granularity: chartGranularity },
					throwOnError: true
				}),
				listAssistantCalls({
					path: { assistant_id: id },
					query: { page: 1, page_size: assistantCallsPageSize },
					throwOnError: true
				})
			]);

			if (requested !== chartPeriod) return;
			analyticsSummary = summaryRes;
			analyticsCallsData = callsRes;
			assistantCalls = assistantCallsRes.items;
			assistantCallsTotal = assistantCallsRes.total;
		},
		{ onError: () => m.errors_loadingdata() }
	);

	$effect(() => {
		if (analyticsFetch.error) toast.error(analyticsFetch.error);
	});

	const learningFetch = createResource(
		async () => {
			const id = page.params.id;
			if (!id) return;
			const requestedPage = pendingLearningPage;
			const result = await listAssistantGuidelines({
				path: { assistant_id: id },
				query: { page: requestedPage, page_size: learningPageSize },
				throwOnError: true
			});
			learningGuidelines = result.items;
			learningTotal = result.total;
			learningPage = requestedPage;
			learningLoaded = true;
		},
		{ onError: () => m.errors_loadingdata() }
	);

	$effect(() => {
		if (learningFetch.error) toast.error(learningFetch.error);
	});

	async function fetchLearningPage(targetPage: number) {
		if (targetPage === learningPage) return;
		pendingLearningPage = targetPage;
		await learningFetch.run();
		if (learningPage !== targetPage) return;
		await tick();
		learningSection?.scrollIntoView({ block: 'start' });
	}

	function learningStatusLabel(status: AssistantGuidelineStatusEnum): string {
		switch (status) {
			case 'active':
				return m.assistants_learning_status_active();
			case 'pending':
				return m.assistants_learning_status_pending();
			case 'reverted':
				return m.assistants_learning_status_reverted();
		}
	}

	function learningStatusVariant(status: AssistantGuidelineStatusEnum): 'success' | 'warning' | 'secondary' {
		if (status === 'active') return 'success';
		if (status === 'pending') return 'warning';
		return 'secondary';
	}

	async function updateChartPeriod(period: DashboardPeriod) {
		if (period === chartPeriod) return;
		chartPeriod = period;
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

	// Sorting for recent calls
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
					comparison = a.called_number.localeCompare(b.called_number);
					break;
				case 'date':
					comparison = parseUTCDate(a.created_at).getTime() - parseUTCDate(b.created_at).getTime();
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
					comparison = (STATUS_PRIORITY[a.status] || 99) - (STATUS_PRIORITY[b.status] || 99);
					break;
			}
			return callSortDirection === 'desc' ? -comparison : comparison;
		});
	});

	// Form state
	let name = $state('');
	let description = $state('');
	let systemPrompt = $state('');
	let voice = $state<VoiceType>(DEFAULT_VOICE); // always coerceVoice()'d from the API on load
	let amplua = $state<YandexAmpluaType>(DEFAULT_AMPLUA);
	let sendFirstMessage = $state(true);
	let firstMessage = $state('');
	let enabledBuiltinTools = $state<BuiltinToolEnum[]>([]);
	let recordingEnabled = $state(true);
	let recordingConsentMessage = $state('');
	let transcriptEmails = $state<string[]>([]);
	let forwardPhoneNumber = $state('');
	let selfImproveEnabled = $state(false);
	let selectedKnowledgeDocIds = $state<string[]>([]);
	let selectedIntegrationConnectionIds = $state<string[] | null>(null);
	let selectedMcpConnectionIds = $state<string[] | null>(null);
	let error = $state('');

	// Test panel state
	let showTestPanel = $state(false);

	let assistantFormRef = $state<AssistantForm>();

	// --- Unsaved changes tracking ---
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
			forwardPhoneNumber,
			selfImproveEnabled,
			selectedKnowledgeDocIds: [...selectedKnowledgeDocIds],
			selectedIntegrationConnectionIds:
				selectedIntegrationConnectionIds === null ? null : [...selectedIntegrationConnectionIds],
			selectedMcpConnectionIds: selectedMcpConnectionIds === null ? null : [...selectedMcpConnectionIds]
		};
	}

	const unsavedTracker = trackUnsaved('assistant', takeSnapshot);

	// Delete confirmation dialog state
	let showDeleteDialog = $state(false);

	function populateForm(assistantData: Assistant) {
		assistant = assistantData;

		name = assistantData.name;
		description = assistantData.description || '';
		systemPrompt = assistantData.system_prompt;
		voice = coerceVoice(assistantData.voice);
		// Legacy rows may hold an amplua incompatible with their current voice — fall back to default.
		amplua = isAmpluaCompatible(voice, assistantData.amplua) ? assistantData.amplua : defaultAmpluaForVoice(voice);
		sendFirstMessage = assistantData.first_message_mode === FirstMessageMode.ASSISTANT_SPEAKS_FIRST;
		firstMessage = assistantData.first_message || '';
		enabledBuiltinTools = assistantData.enabled_builtin_tools || [];
		recordingEnabled = assistantData.recording_enabled ?? true;
		recordingConsentMessage = assistantData.recording_consent_message || '';
		transcriptEmails = assistantData.transcript_email_recipients ?? [];
		forwardPhoneNumber = assistantData.forward_phone_number || '';
		selfImproveEnabled = assistantData.self_improve_enabled ?? false;
		selectedKnowledgeDocIds = (assistantData.knowledge_documents ?? []).map((doc) => doc.id);
		selectedIntegrationConnectionIds = assistantData.enabled_integration_connection_ids ?? null;
		selectedMcpConnectionIds = assistantData.enabled_mcp_connection_ids ?? null;

		// Take a snapshot of the initial form state for unsaved changes detection.
		// Use queueMicrotask to ensure all $state bindings have settled.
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

			await updateAssistant({ path: { assistant_id: id }, body: payload, throwOnError: true });

			unsavedTracker.capture();
			toast.success(m.toasts_assistantupdated());
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtoupdate()) }
	);

	const deleteAction = createResource(
		async () => {
			const id = page.params.id;
			if (!id) {
				toast.error(m.errors_assistantnotfound());
				return;
			}
			// Optimistic: hide from the list and leave immediately; reconcile on the list's next fetch.
			removedAssistantIds.add(id);
			unsavedTracker.release();
			showDeleteDialog = false;
			goto('/dashboard/assistants');
			try {
				await deleteAssistant({ path: { assistant_id: id }, throwOnError: true });
				toast.success(m.toasts_assistantdeleted());
			} catch (err) {
				// Toast directly: the detail page unmounted on nav, so the deleteAction.error $effect won't fire.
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
		{ onError: (err) => getErrorMessage(err, m.errors_failedtoclone()) }
	);

	$effect(() => {
		if (saveAction.error) toast.error(saveAction.error);
	});
	$effect(() => {
		if (deleteAction.error) toast.error(deleteAction.error);
	});
	$effect(() => {
		if (cloneAction.error) toast.error(cloneAction.error);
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
		if (tab === 'analytics' && !analyticsSummary) {
			void analyticsFetch.run();
		}
		if (tab === 'learning' && !learningLoaded && !learningFetch.isLoading) {
			void learningFetch.run();
		}
	}

	// Re-sync the form only when the loaded record changes (navigation/clone) — not on a same-record
	// data refresh, which would clobber unsaved edits.
	let loadedAssistantId: string | undefined;
	$effect(() => {
		const a = data.assistant;
		if (!a || a.id === loadedAssistantId) return;
		loadedAssistantId = a.id;
		untrack(() => populateForm(a));
	});
</script>

<DashboardPageMeta title={assistant?.name ?? m.assistants_title()} />

<div class="space-y-6">
	<PageHeader
		backHref="/dashboard/assistants"
		title={assistant?.name ?? m.assistants_editassistant()}
		description={m.assistants_editassistantdesc()}
	>
		{#snippet actions()}
			{#if assistant && !isActioning}
				<Button
					variant="outline"
					onclick={handleClone}
					disabled={cloneAction.isLoading || saveAction.isLoading || deleteAction.isLoading}
				>
					{#if cloneAction.isLoading}
						<Spinner class="mr-2" />
					{/if}
					<Copy class="mr-2 h-4 w-4" />
					{m.assistants_clone()}
				</Button>
				<Button onclick={() => (showTestPanel = !showTestPanel)}>
					{#if showTestPanel}
						{m.common_cancel()}
					{:else}
						<FlaskConical class="mr-2 h-4 w-4" />
						{m.assistants_test()}
					{/if}
				</Button>
			{/if}
		{/snippet}
	</PageHeader>

	<!-- Test Panel -->
	{#if showTestPanel}
		<AssistantTestCard
			assistantId={page.params.id!}
			hasConnectedSystems={assistantHasConnections}
			onclose={() => (showTestPanel = false)}
		/>
	{/if}

	<!-- Tab navigation -->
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

	<!-- Configuration Tab -->
	{#if activeTab === 'config'}
		<!-- Skeleton only while navigating away (delete/clone); an in-place save keeps the form mounted so its loaded pickers survive. -->
		{#if deleteAction.isLoading || cloneAction.isLoading}
			<div class="space-y-6">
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
									<div class="skeleton-shimmer h-10 w-full rounded-sm"></div>
								</div>
								<div class="space-y-2">
									<div class="skeleton-shimmer h-4 w-20 rounded-sm"></div>
									<div class="skeleton-shimmer h-10 w-full rounded-sm"></div>
								</div>
							</div>
						</CardContent>
					</Card>
				{/each}
				<div class="flex gap-4">
					<div class="skeleton-shimmer h-10 w-32 rounded-sm"></div>
					<div class="skeleton-shimmer h-10 w-24 rounded-sm"></div>
				</div>
			</div>
		{:else if assistant}
			<form onsubmit={handleSubmit} novalidate class="space-y-6">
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
					bind:forwardPhoneNumber
					bind:selectedKnowledgeDocIds
					bind:selfImproveEnabled
					bind:selectedIntegrationConnectionIds
					bind:selectedMcpConnectionIds
					selectedRoleKey={assistant?.role_type}
					disabled={saveAction.isLoading}
					hiredAtLabel={assistant ? m.assistants_detail_hired({ date: formatDate(assistant.created_at) }) : undefined}
					{profileSlot}
				/>

				<div class="flex items-center justify-between">
					<div class="flex gap-4">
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
					</div>
					<Button
						variant="destructive"
						onclick={handleDelete}
						disabled={saveAction.isLoading || deleteAction.isLoading}
					>
						{#if deleteAction.isLoading}
							<Spinner class="mr-2" />
						{/if}
						{m.assistants_deleteassistant()}
					</Button>
				</div>
			</form>
		{/if}
	{/if}

	{#if activeTab === 'learning'}
		{#if learningFetch.isLoading && !learningLoaded}
			<div class="space-y-4">
				{#each Array.from({ length: 3 }) as _, i (i)}
					<Card>
						<CardContent class="space-y-3 p-6">
							<div class="skeleton-shimmer h-4 w-28 rounded-sm"></div>
							<div class="skeleton-shimmer h-5 w-3/4 rounded-sm"></div>
							<div class="skeleton-shimmer h-14 w-full rounded-sm"></div>
						</CardContent>
					</Card>
				{/each}
			</div>
		{:else if learningGuidelines.length === 0}
			<EmptyState
				icon={History}
				title={m.assistants_learning_emptytitle()}
				description={m.assistants_learning_emptydesc()}
			/>
		{:else}
			<div class="scroll-mt-4 space-y-4" bind:this={learningSection}>
				<div class="flex items-start justify-between gap-4">
					<div>
						<h2 class="text-2xl font-semibold tracking-tight">{m.assistants_learning_title()}</h2>
						<p class="text-muted-foreground mt-1 text-sm">{m.assistants_learning_titledesc()}</p>
					</div>
					<Badge variant="secondary">{learningTotal}</Badge>
				</div>

				{#each learningGuidelines as guideline (guideline.id)}
					<Card>
						<CardHeader>
							<div class="flex flex-wrap items-center justify-between gap-3">
								<Badge variant={learningStatusVariant(guideline.status)}>
									{learningStatusLabel(guideline.status)}
								</Badge>
								<span class="text-muted-foreground text-xs">{formatDate(guideline.created_at)}</span>
							</div>
							<CardTitle class="text-base leading-relaxed">{guideline.guideline}</CardTitle>
						</CardHeader>
						<CardContent class="space-y-4">
							<div>
								<p class="text-muted-foreground mb-1 text-xs font-medium tracking-wide uppercase">
									{m.assistants_learning_reason()}
								</p>
								<p class="text-sm leading-relaxed">{guideline.reason}</p>
							</div>
							<div class="bg-muted/50 rounded-lg p-4">
								<div
									class="text-muted-foreground mb-2 flex items-center gap-2 text-xs font-medium tracking-wide uppercase"
								>
									<Quote class="h-3.5 w-3.5" />
									{m.assistants_learning_evidence()}
								</div>
								<blockquote class="text-sm leading-relaxed whitespace-pre-line">
									{guideline.transcript_excerpt}
								</blockquote>
							</div>
							{#if guideline.source_call_id}
								<Button variant="outline" size="sm" href={`/dashboard/calls/${guideline.source_call_id}`}>
									<PhoneCall class="mr-2 h-4 w-4" />
									{m.assistants_learning_call()}
								</Button>
							{/if}
						</CardContent>
					</Card>
				{/each}

				<Pagination
					currentPage={learningPage}
					totalPages={learningTotalPages}
					totalItems={learningTotal}
					pageSize={learningPageSize}
					isLoading={learningFetch.isLoading}
					onchange={fetchLearningPage}
				/>
			</div>
		{/if}
	{/if}

	<!-- Analytics Tab -->
	{#if activeTab === 'analytics'}
		{#if analyticsFetch.isLoading && !analyticsSummary}
			<!-- Analytics Skeleton (only on initial load) -->
			<div class="space-y-6">
				<div class="grid gap-4 @xl:grid-cols-2 @4xl:grid-cols-4">
					{#each Array.from({ length: 4 }) as _, i (i)}
						<Card>
							<CardContent class="p-6">
								<div class="skeleton-shimmer h-4 w-20 rounded-sm"></div>
								<div class="skeleton-shimmer mt-2 h-8 w-16 rounded-sm"></div>
							</CardContent>
						</Card>
					{/each}
				</div>
				<Card>
					<CardContent class="p-6">
						<div class="skeleton-shimmer h-64 rounded-sm"></div>
					</CardContent>
				</Card>
			</div>
		{:else if analyticsSummary}
			<div class="space-y-6">
				<!-- Period Selector -->
				<div class="flex items-center justify-between">
					<div>
						<h2 class="text-2xl font-semibold tracking-tight">{m.assistants_analytics_title()}</h2>
						<p class="text-muted-foreground text-sm">{m.assistants_analytics_titledesc()}</p>
					</div>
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
				</div>

				<!-- Summary Cards -->
				<div class="grid gap-4 @xl:grid-cols-2 @4xl:grid-cols-4">
					<Card>
						<CardContent class="p-6">
							<div class="text-muted-foreground text-sm font-medium">{m.dashboard_totalcalls()}</div>
							<div class="mt-1 text-2xl font-bold">{analyticsSummary.total_calls}</div>
							<div class="text-muted-foreground mt-1 text-xs">
								{analyticsSummary.completed_calls}
								{m.assistants_analytics_completed()}
							</div>
						</CardContent>
					</Card>
					<Card>
						<CardContent class="p-6">
							<div class="text-muted-foreground text-sm font-medium">{m.dashboard_successrate()}</div>
							<div class="mt-1 text-2xl font-bold {successRateTone}">
								{analyticsSummary.total_calls === 0 ? '-' : `${formatNumber(analyticsSummary.success_rate, 1)}%`}
							</div>
							<div class="text-muted-foreground mt-1 text-xs">
								{analyticsSummary.error_calls}
								{m.assistants_analytics_errors()}
							</div>
						</CardContent>
					</Card>
					<Card>
						<CardContent class="p-6">
							<div class="text-muted-foreground text-sm font-medium">{m.dashboard_totalduration()}</div>
							<div class="mt-1 text-2xl font-bold">{formatDuration(analyticsSummary.total_duration)}</div>
							<div class="text-muted-foreground mt-1 text-xs">
								{m.assistants_analytics_avgduration()}: {formatDuration(Math.round(analyticsSummary.avg_duration))}
							</div>
						</CardContent>
					</Card>
					<Card>
						<CardContent class="p-6">
							<div class="text-muted-foreground text-sm font-medium">{m.assistants_analytics_sentiment()}</div>
							<div class="mt-1 text-lg font-semibold">
								{getSentimentLabel(analyticsSummary.sentiment)}
							</div>
							<div class="text-muted-foreground mt-1 text-xs">
								{m.assistants_analytics_analyzed({ count: analyticsSummary.sentiment.total })}
							</div>
						</CardContent>
					</Card>
				</div>

				<!-- Call Volume Chart -->
				{#if analyticsCallsData}
					<Card>
						<CardHeader>
							<CardTitle>{m.assistants_analytics_callvolume()}</CardTitle>
							<CardDescription>
								{m.assistants_analytics_callvolumedesc()}
							</CardDescription>
						</CardHeader>
						<CardContent>
							<CallChart data={analyticsCallsData.items} granularity={chartGranularity} />
						</CardContent>
					</Card>
				{/if}

				<!-- Cost Summary & Sentiment Breakdown (Side by Side) -->
				<div class="grid gap-4 @2xl:grid-cols-2">
					<!-- Cost Summary -->
					<Card>
						<CardHeader>
							<CardTitle>{m.assistants_analytics_costsummary()}</CardTitle>
							<CardDescription>{m.assistants_analytics_costsummarydesc()}</CardDescription>
						</CardHeader>
						<CardContent>
							<div class="grid gap-4 @xl:grid-cols-2">
								<div>
									<div class="text-muted-foreground text-sm">{m.dashboard_totalcost()}</div>
									<div class="text-2xl font-bold">
										{formatCostMinor(analyticsSummary.total_cost, analyticsSummary.currency)}
									</div>
								</div>
								<div>
									<div class="text-muted-foreground text-sm">{m.assistants_analytics_avgcostpercall()}</div>
									<div class="text-2xl font-bold">
										{formatCostMinor(analyticsSummary.avg_cost, analyticsSummary.currency)}
									</div>
								</div>
							</div>
						</CardContent>
					</Card>

					<!-- Sentiment Breakdown -->
					<SentimentBreakdown sentiment={analyticsSummary.sentiment} />
				</div>

				<Card>
					<CardHeader class="flex flex-row items-center justify-between gap-4">
						<div class="min-w-0 flex-1 space-y-1.5">
							<CardTitle>{m.assistants_analytics_recentcalls()}</CardTitle>
							<CardDescription>{m.assistants_analytics_recentcallsdesc()}</CardDescription>
						</div>
						{#if assistantCallsTotal > assistantCallsPageSize}
							<Button variant="outline" size="sm" href="/dashboard/calls">
								{m.common_viewall()}
							</Button>
						{/if}
					</CardHeader>
					<CardContent>
						{#if assistantCalls.length === 0}
							<div class="text-muted-foreground py-8 text-center text-sm">
								{m.assistants_analytics_recentcallsempty()}
							</div>
						{:else}
							<!-- Mobile card view -->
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
															<p class="truncate font-medium">{call.called_number}</p>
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
														<StatusBadge kind="call" status={call.status} />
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

							<!-- Desktop table view -->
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
														<span class="font-medium">{call.called_number}</span>
													</TableCell>
													<TableCell>{formatDuration(call.duration)}</TableCell>
													<TableCell>{callCostLabel(call.billed_cost, call.currency)}</TableCell>
													<TableCell>
														<StatusBadge kind="call" status={call.status} />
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
		{:else}
			<Card>
				<CardContent class="p-6 text-center">
					<p class="text-muted-foreground">{m.assistants_analytics_nodata()}</p>
				</CardContent>
			</Card>
		{/if}
	{/if}
</div>

<!-- Delete Confirmation Dialog -->
<ConfirmDialog
	bind:open={showDeleteDialog}
	title={m.assistants_deleteassistanttitle()}
	description={m.assistants_confirmdelete()}
	loading={deleteAction.isLoading}
	onConfirm={confirmDelete}
/>
