<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { callStatusLabel } from '$lib/i18n/lookups.js';
	import { beforeNavigate, goto } from '$app/navigation';
	import { page } from '$app/state';
	import { untrack } from 'svelte';
	import {
		cloneAssistant,
		deleteAssistant,
		getAnalyticsSummary,
		getCallsAnalytics,
		getLinkedSources,
		linkAssistant,
		listAssistantCalls,
		unlinkAssistant,
		updateAssistant
	} from '$lib/api/generated';
	import type {
		AssistantResponse as Assistant,
		AssistantUpdate,
		CallResponse as Call,
		AnalyticsSummary,
		AnalyticsCallsResponse,
		BuiltinToolEnum
	} from '$lib/api/generated';

	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Badge } from '$lib/components/ui/badge';
	import { Table, TableBody, TableCell, TableHeader, TableRow, SortableTableHead } from '$lib/components/ui/table';
	import { CallChart } from '$lib/components/ui/chart';
	import { SentimentBreakdown } from '$lib/components/ui/sentiment-breakdown';
	import { AssistantForm } from '$lib/components/assistant-form';
	import { AssistantTestCard } from '$lib/components/assistant-test-card';
	import { Dialog } from '$lib/components/ui/dialog';
	import { ConfirmDialog } from '$lib/components/ui/confirm-dialog';
	import { Alert } from '$lib/components/ui/alert';
	import { PageHeader } from '$lib/components/ui/page-header';
	import { TabNavigation } from '$lib/components/ui/tab-navigation';
	import { SegmentedControl } from '$lib/components/ui/segmented-control';
	import { AvatarUpload } from '$lib/components/ui/avatar';
	import { FlaskConical, Copy, Send, Inbox, Eye, User, BarChart3 } from 'lucide-svelte';
	import {
		getStatusBadgeVariant,
		STATUS_PRIORITY,
		CallDirection,
		FirstMessageMode,
		VoicemailAction,
		DEFAULT_VAD_MODE,
		DEFAULT_SILENCE_TIMEOUT_SECONDS,
		DEFAULT_MAX_DURATION_SECONDS,
		PERIOD_DAYS,
		LEGACY_PERIOD_GRANULARITY,
		type LegacyChartPeriod,
		type VoicemailActionType
	} from '$lib/constants';
	import {
		formatCost,
		formatCostMinor,
		formatDate,
		formatDateISO,
		formatDuration,
		formatNumber,
		getErrorMessage,
		parseUTCDate,
		toggleSort,
		type SortDirection
	} from '$lib/utils';

	let { data } = $props();

	type Tab = 'config' | 'analytics';
	type CallSortColumn = 'direction' | 'number' | 'duration' | 'cost' | 'status' | 'date';
	let activeTab: Tab = $state('config');
	let assistant: Assistant | null = $state(null);
	$effect.pre(() => void (assistant = data.assistant));

	// Analytics state
	let analyticsSummary: AnalyticsSummary | null = $state(null);
	let analyticsCallsData: AnalyticsCallsResponse | null = $state(null);
	let assistantCalls: Call[] = $state([]);
	let assistantCallsTotal = $state(0);
	let isLoadingAnalytics = $state(false);
	let chartPeriod: LegacyChartPeriod = $state('7d');
	let chartGranularity = $derived(LEGACY_PERIOD_GRANULARITY[chartPeriod]);
	const assistantCallsPageSize = 10;

	async function loadAnalytics(showLoading = true) {
		const id = page.params.id;
		if (!id) return;

		if (showLoading) {
			isLoadingAnalytics = true;
		}
		try {
			const endDate = formatDateISO(new Date());
			const startDate = formatDateISO(new Date(Date.now() - PERIOD_DAYS[chartPeriod] * 24 * 60 * 60 * 1000));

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

			analyticsSummary = summaryRes;
			analyticsCallsData = callsRes;
			assistantCalls = assistantCallsRes.items;
			assistantCallsTotal = assistantCallsRes.total;
		} catch (err) {
			console.error('Failed to load analytics:', err);
			toast.error(m.errors_loadingdata());
		} finally {
			if (showLoading) {
				isLoadingAnalytics = false;
			}
		}
	}

	async function updateChartPeriod(period: LegacyChartPeriod) {
		if (period === chartPeriod) return;
		chartPeriod = period;
		await loadAnalytics(false);
	}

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
	let llmModel = $state('');
	let temperature = $state(0.7);
	let vadMode = $state(DEFAULT_VAD_MODE);
	let silenceTimeoutSeconds = $state(DEFAULT_SILENCE_TIMEOUT_SECONDS);
	let maxDurationSeconds = $state(DEFAULT_MAX_DURATION_SECONDS);
	let voice = $state<Assistant['voice']>('alloy');
	let language = $state<Assistant['language']>('ru');
	let sendFirstMessage = $state(true);
	let firstMessage = $state('');
	let toolsJson = $state('');
	let enabledBuiltinTools = $state<BuiltinToolEnum[]>([]);
	let voicemailDetection = $state(false);
	let voicemailAction = $state<VoicemailActionType>(VoicemailAction.HANGUP);
	let voicemailMessage = $state('');
	let recordingEnabled = $state(true);
	let recordingConsentMessage = $state('');
	let transcriptEmails = $state<string[]>([]);
	let forwardPhoneNumber = $state('');
	let selfImproveEnabled = $state(false);
	let autoRetryEnabled = $state(false);
	let autoRetryMaxAttempts = $state(3);
	let autoRetryDelayMinutes = $state(60);
	let selectedKnowledgeDocIds = $state<string[]>([]);
	let selectedWebsiteSourceIds = $state<string[]>([]);
	let selectedIntegrationConnectionIds = $state<string[] | null>(null);
	let error = $state('');
	let isLoading = $state(false);
	let isSaving = $state(false);
	let isDeleting = $state(false);
	let isCloning = $state(false);

	// Test panel state
	let showTestPanel = $state(false);

	let assistantFormRef = $state<AssistantForm>();
	let needsKnowledgeLoad = $state(false);

	$effect(() => {
		if (needsKnowledgeLoad && assistantFormRef) {
			needsKnowledgeLoad = false;
			assistantFormRef.loadKnowledgeDocuments();
			assistantFormRef.loadIntegrations();
		}
	});

	// --- Unsaved changes tracking ---
	interface FormSnapshot {
		name: string;
		description: string;
		systemPrompt: string;
		llmModel: string;
		temperature: number;
		vadMode: string;
		silenceTimeoutSeconds: number;
		maxDurationSeconds: number;
		voice: string;
		language: string;
		sendFirstMessage: boolean;
		firstMessage: string;
		toolsJson: string;
		enabledBuiltinTools: string[];
		voicemailDetection: boolean;
		voicemailAction: string;
		voicemailMessage: string;
		recordingEnabled: boolean;
		recordingConsentMessage: string;
		transcriptEmails: string[];
		forwardPhoneNumber: string;
		selfImproveEnabled: boolean;
		autoRetryEnabled: boolean;
		autoRetryMaxAttempts: number;
		autoRetryDelayMinutes: number;
		selectedKnowledgeDocIds: string[];
		selectedWebsiteSourceIds: string[];
		selectedIntegrationConnectionIds: string[] | null;
	}

	let savedSnapshot: FormSnapshot | null = $state(null);

	function takeSnapshot(): FormSnapshot {
		return {
			name,
			description,
			systemPrompt,
			llmModel,
			temperature,
			vadMode,
			silenceTimeoutSeconds,
			maxDurationSeconds,
			voice,
			language,
			sendFirstMessage,
			firstMessage,
			toolsJson,
			enabledBuiltinTools: [...enabledBuiltinTools],
			voicemailDetection,
			voicemailAction,
			voicemailMessage,
			recordingEnabled,
			recordingConsentMessage,
			transcriptEmails: [...transcriptEmails],
			forwardPhoneNumber,
			selfImproveEnabled,
			autoRetryEnabled,
			autoRetryMaxAttempts,
			autoRetryDelayMinutes,
			selectedKnowledgeDocIds: [...selectedKnowledgeDocIds],
			selectedWebsiteSourceIds: [...selectedWebsiteSourceIds],
			selectedIntegrationConnectionIds:
				selectedIntegrationConnectionIds === null ? null : [...selectedIntegrationConnectionIds]
		};
	}

	let hasUnsavedChanges = $derived.by(() => {
		if (!savedSnapshot || isLoading) return false;
		const current = takeSnapshot();
		return (
			current.name !== savedSnapshot.name ||
			current.description !== savedSnapshot.description ||
			current.systemPrompt !== savedSnapshot.systemPrompt ||
			current.llmModel !== savedSnapshot.llmModel ||
			current.temperature !== savedSnapshot.temperature ||
			current.vadMode !== savedSnapshot.vadMode ||
			current.silenceTimeoutSeconds !== savedSnapshot.silenceTimeoutSeconds ||
			current.maxDurationSeconds !== savedSnapshot.maxDurationSeconds ||
			current.voice !== savedSnapshot.voice ||
			current.language !== savedSnapshot.language ||
			current.sendFirstMessage !== savedSnapshot.sendFirstMessage ||
			current.firstMessage !== savedSnapshot.firstMessage ||
			current.toolsJson !== savedSnapshot.toolsJson ||
			JSON.stringify(current.enabledBuiltinTools) !== JSON.stringify(savedSnapshot.enabledBuiltinTools) ||
			current.voicemailDetection !== savedSnapshot.voicemailDetection ||
			current.voicemailAction !== savedSnapshot.voicemailAction ||
			current.voicemailMessage !== savedSnapshot.voicemailMessage ||
			current.recordingEnabled !== savedSnapshot.recordingEnabled ||
			current.recordingConsentMessage !== savedSnapshot.recordingConsentMessage ||
			JSON.stringify(current.transcriptEmails) !== JSON.stringify(savedSnapshot.transcriptEmails) ||
			current.forwardPhoneNumber !== savedSnapshot.forwardPhoneNumber ||
			current.selfImproveEnabled !== savedSnapshot.selfImproveEnabled ||
			current.autoRetryEnabled !== savedSnapshot.autoRetryEnabled ||
			current.autoRetryMaxAttempts !== savedSnapshot.autoRetryMaxAttempts ||
			current.autoRetryDelayMinutes !== savedSnapshot.autoRetryDelayMinutes ||
			JSON.stringify(current.selectedKnowledgeDocIds) !== JSON.stringify(savedSnapshot.selectedKnowledgeDocIds) ||
			JSON.stringify(current.selectedWebsiteSourceIds) !== JSON.stringify(savedSnapshot.selectedWebsiteSourceIds) ||
			JSON.stringify(current.selectedIntegrationConnectionIds) !==
				JSON.stringify(savedSnapshot.selectedIntegrationConnectionIds)
		);
	});

	// Navigation guard dialog state
	let showUnsavedDialog = $state(false);
	let pendingNavigation: (() => void) | null = $state(null);

	// Delete confirmation dialog state
	let showDeleteDialog = $state(false);

	beforeNavigate((navigation) => {
		if (hasUnsavedChanges && !showUnsavedDialog) {
			navigation.cancel();
			pendingNavigation = () => {
				savedSnapshot = null; // Clear snapshot to allow navigation
				if (navigation.to?.url) {
					goto(navigation.to.url.pathname);
				}
			};
			showUnsavedDialog = true;
		}
	});

	// Browser close/refresh guard
	$effect(() => {
		if (!hasUnsavedChanges) return;
		const handleBeforeUnload = (e: BeforeUnloadEvent) => {
			e.preventDefault();
		};
		window.addEventListener('beforeunload', handleBeforeUnload);
		return () => window.removeEventListener('beforeunload', handleBeforeUnload);
	});

	function discardChangesAndNavigate() {
		showUnsavedDialog = false;
		pendingNavigation?.();
		pendingNavigation = null;
	}

	function cancelNavigation() {
		showUnsavedDialog = false;
		pendingNavigation = null;
	}

	function populateForm(assistantData: Assistant) {
		assistant = assistantData;

		name = assistantData.name;
		description = assistantData.description || '';
		systemPrompt = assistantData.system_prompt;
		llmModel = assistantData.llm_model;
		temperature = assistantData.temperature;
		vadMode = assistantData.vad_mode ?? DEFAULT_VAD_MODE;
		silenceTimeoutSeconds = assistantData.silence_timeout_seconds ?? DEFAULT_SILENCE_TIMEOUT_SECONDS;
		maxDurationSeconds = assistantData.max_duration_seconds ?? DEFAULT_MAX_DURATION_SECONDS;
		voice = assistantData.voice;
		language = assistantData.language;
		sendFirstMessage = assistantData.first_message_mode === FirstMessageMode.ASSISTANT_SPEAKS_FIRST;
		firstMessage = assistantData.first_message || '';
		toolsJson = assistantData.tools?.length ? JSON.stringify(assistantData.tools, null, 2) : '';
		enabledBuiltinTools = assistantData.enabled_builtin_tools || [];
		voicemailDetection = assistantData.voicemail_detection ?? false;
		voicemailAction = assistantData.voicemail_action ?? VoicemailAction.HANGUP;
		voicemailMessage = assistantData.voicemail_message || '';
		recordingEnabled = assistantData.recording_enabled ?? true;
		recordingConsentMessage = assistantData.recording_consent_message || '';
		transcriptEmails = assistantData.transcript_email_recipients ?? [];
		forwardPhoneNumber = assistantData.forward_phone_number || '';
		selfImproveEnabled = assistantData.self_improve_enabled ?? false;
		autoRetryEnabled = assistantData.auto_retry_enabled ?? false;
		autoRetryMaxAttempts = assistantData.auto_retry_max_attempts ?? 3;
		autoRetryDelayMinutes = assistantData.auto_retry_delay_minutes ?? 60;
		selectedKnowledgeDocIds = (assistantData.knowledge_documents ?? [])
			.filter((doc) => doc.source_type === 'upload')
			.map((doc) => doc.id);
		selectedIntegrationConnectionIds = assistantData.enabled_integration_connection_ids ?? null;

		needsKnowledgeLoad = true;

		// Load linked website source IDs for this assistant.
		getLinkedSources({ path: { assistant_id: assistantData.id }, throwOnError: true }).then((ids) => {
			selectedWebsiteSourceIds = ids;
			// Re-take snapshot after website sources are loaded.
			queueMicrotask(() => {
				savedSnapshot = takeSnapshot();
			});
		});

		// Take a snapshot of the initial form state for unsaved changes detection.
		// Use queueMicrotask to ensure all $state bindings have settled.
		queueMicrotask(() => {
			savedSnapshot = takeSnapshot();
		});
	}

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();
		error = '';

		const isValid = await assistantFormRef?.validate();
		if (!isValid) return;

		isSaving = true;

		try {
			const id = page.params.id;
			if (!id) {
				error = m.errors_assistantnotfound();
				return;
			}

			const payload: AssistantUpdate = {
				name,
				description: description || null,
				system_prompt: systemPrompt,
				llm_model: llmModel,
				temperature,
				vad_mode: vadMode,
				silence_timeout_seconds: silenceTimeoutSeconds,
				max_duration_seconds: maxDurationSeconds,
				voice,
				language,
				first_message_mode: sendFirstMessage
					? FirstMessageMode.ASSISTANT_SPEAKS_FIRST
					: FirstMessageMode.USER_SPEAKS_FIRST,
				first_message: firstMessage || null,
				tools: toolsJson.trim() ? JSON.parse(toolsJson) : [],
				enabled_builtin_tools: enabledBuiltinTools,
				voicemail_detection: voicemailDetection,
				voicemail_action: voicemailAction,
				voicemail_message: voicemailMessage || null,
				recording_enabled: recordingEnabled,
				recording_consent_message: recordingConsentMessage || null,
				transcript_email_recipients: transcriptEmails,
				forward_phone_number: forwardPhoneNumber || null,
				self_improve_enabled: selfImproveEnabled,
				auto_retry_enabled: autoRetryEnabled,
				auto_retry_max_attempts: autoRetryMaxAttempts,
				auto_retry_delay_minutes: autoRetryDelayMinutes,
				knowledge_document_ids: selectedKnowledgeDocIds,
				enabled_integration_connection_ids: selectedIntegrationConnectionIds
			};

			await updateAssistant({ path: { assistant_id: id }, body: payload, throwOnError: true });

			// Sync website source links (link added / unlink removed).
			if (savedSnapshot) {
				const addedSources = selectedWebsiteSourceIds.filter(
					(sid) => !savedSnapshot!.selectedWebsiteSourceIds.includes(sid)
				);
				const removedSources = savedSnapshot.selectedWebsiteSourceIds.filter(
					(sid) => !selectedWebsiteSourceIds.includes(sid)
				);
				await Promise.all([
					...addedSources.map((sid) =>
						linkAssistant({
							path: { source_id: sid },
							body: { assistant_id: id },
							throwOnError: true
						})
					),
					...removedSources.map((sid) =>
						unlinkAssistant({
							path: { source_id: sid },
							body: { assistant_id: id },
							throwOnError: true
						})
					)
				]);
			}

			savedSnapshot = takeSnapshot();
			toast.success(m.toasts_assistantupdated());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtoupdate()));
		} finally {
			isSaving = false;
		}
	}

	function handleDelete() {
		showDeleteDialog = true;
	}

	async function confirmDelete() {
		isDeleting = true;

		try {
			const id = page.params.id;
			if (!id) {
				toast.error(m.errors_assistantnotfound());
				return;
			}

			await deleteAssistant({ path: { assistant_id: id }, throwOnError: true });
			savedSnapshot = null; // Prevent unsaved changes guard on navigation
			showDeleteDialog = false;
			toast.success(m.toasts_assistantdeleted());
			goto('/dashboard/assistants');
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtodelete()));
		} finally {
			isDeleting = false;
		}
	}

	async function handleClone() {
		isCloning = true;

		try {
			const id = page.params.id;
			if (!id) {
				toast.error(m.errors_assistantnotfound());
				return;
			}

			const cloned = await cloneAssistant({ path: { assistant_id: id }, throwOnError: true });
			savedSnapshot = null; // Prevent unsaved changes guard on navigation
			toast.success(m.toasts_assistantcloned());
			goto(`/dashboard/assistants/${cloned.id}`);
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtoclone()));
		} finally {
			isCloning = false;
		}
	}

	function switchTab(tab: Tab) {
		activeTab = tab;
		if (tab === 'analytics' && !analyticsSummary) {
			loadAnalytics();
		}
	}

	// Populate form from load function data; re-populate when data changes (e.g. after cloning navigates to new ID).
	// untrack prevents Svelte from deep-tracking every property read inside populateForm,
	// which would cause the effect to re-fire whenever any bindable form state changes.
	$effect(() => {
		const assistant = data.assistant;
		untrack(() => populateForm(assistant));
	});
</script>

<div class="space-y-8">
	<!--
		No ``leading`` avatar here — the ``Об ассистенте`` card below is
		already the identity surface (xl avatar + name + voice + description).
		Rendering a second avatar in the page header made the detail view
		repeat the same identicon twice within one viewport, and the ring/tint
		system had to diverge between the two instances. Keeping the header
		purely typographic: name as title, "hired on" as subtitle.
	-->
	<PageHeader
		backHref="/dashboard/assistants"
		title={assistant?.name ?? m.assistants_editassistant()}
		description={m.assistants_editassistantdesc()}
	>
		{#snippet actions()}
			{#if assistant && !isLoading}
				<Button variant="outline" onclick={handleClone} disabled={isCloning || isSaving || isDeleting}>
					{#if isCloning}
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
		<AssistantTestCard assistantId={page.params.id!} onclose={() => (showTestPanel = false)} />
	{/if}

	<!-- Tab navigation -->
	<TabNavigation
		tabs={[
			{ id: 'config', label: m.assistants_tabs_configuration(), icon: User },
			{ id: 'analytics', label: m.assistants_tabs_analytics(), icon: BarChart3 }
		]}
		{activeTab}
		onTabChange={(tab) => switchTab(tab as Tab)}
	/>

	{#if error}
		<Alert variant="error">{error}</Alert>
	{/if}

	<!-- Configuration Tab -->
	{#if activeTab === 'config'}
		{#if isLoading}
			<!-- Skeleton Loading State -->
			<div class="space-y-6">
				{#each Array(4) as _, i (i)}
					<Card>
						<CardHeader>
							<div class="skeleton-shimmer h-6 w-32 rounded"></div>
							<div class="skeleton-shimmer mt-1.5 h-4 w-48 rounded"></div>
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
				<div class="flex gap-4">
					<div class="skeleton-shimmer h-10 w-32 rounded"></div>
					<div class="skeleton-shimmer h-10 w-24 rounded"></div>
				</div>
			</div>
		{:else if assistant}
			<form onsubmit={handleSubmit} novalidate class="space-y-6">
				<!--
					``profileSlot`` hands AssistantForm the live avatar + upload
					controls. The detail page embeds ``AvatarUpload`` directly
					(avatar + upload/delete buttons + hint); the create page
					embeds a read-only preview seeded by the in-progress name.
				-->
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
					bind:llmModel
					bind:temperature
					bind:vadMode
					bind:silenceTimeoutSeconds
					bind:maxDurationSeconds
					bind:voice
					bind:sendFirstMessage
					bind:firstMessage
					bind:toolsJson
					bind:enabledBuiltinTools
					bind:voicemailDetection
					bind:voicemailAction
					bind:voicemailMessage
					bind:recordingEnabled
					bind:recordingConsentMessage
					bind:transcriptEmails
					bind:forwardPhoneNumber
					bind:selectedKnowledgeDocIds
					bind:selectedWebsiteSourceIds
					bind:selfImproveEnabled
					bind:autoRetryEnabled
					bind:autoRetryMaxAttempts
					bind:autoRetryDelayMinutes
					bind:selectedIntegrationConnectionIds
					selectedRoleKey={assistant?.role_type}
					disabled={isSaving}
					hiredAtLabel={assistant ? m.assistants_detail_hired({ date: formatDate(assistant.created_at) }) : undefined}
					{profileSlot}
				/>

				<div class="flex items-center justify-between">
					<div class="flex gap-4">
						<Button type="submit" disabled={isSaving || isDeleting}>
							{#if isSaving}
								<Spinner />
							{/if}
							{m.assistants_savechanges()}
						</Button>
						<Button variant="outline" href="/dashboard/assistants" disabled={isSaving || isDeleting}>
							{m.common_cancel()}
						</Button>
					</div>
					<Button variant="destructive" onclick={handleDelete} disabled={isSaving || isDeleting}>
						{#if isDeleting}
							<Spinner class="mr-2" />
						{/if}
						{m.assistants_deleteassistant()}
					</Button>
				</div>
			</form>
		{/if}
	{/if}

	<!-- Analytics Tab -->
	{#if activeTab === 'analytics'}
		{#if isLoadingAnalytics && !analyticsSummary}
			<!-- Analytics Skeleton (only on initial load) -->
			<div class="space-y-6">
				<div class="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
					{#each Array(4) as _, i (i)}
						<Card>
							<CardContent class="p-6">
								<div class="skeleton-shimmer h-4 w-20 rounded"></div>
								<div class="skeleton-shimmer mt-2 h-8 w-16 rounded"></div>
							</CardContent>
						</Card>
					{/each}
				</div>
				<Card>
					<CardContent class="p-6">
						<div class="skeleton-shimmer h-64 rounded"></div>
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
							{ id: '7d', label: m.dashboard_period7d() },
							{ id: '30d', label: m.dashboard_period30d() },
							{ id: '90d', label: m.dashboard_period90d() }
						]}
						value={chartPeriod}
						onchange={(id) => updateChartPeriod(id as LegacyChartPeriod)}
					/>
				</div>

				<!-- Summary Cards -->
				<div class="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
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
							<div class="mt-1 text-2xl font-bold">
								<Badge
									variant={analyticsSummary.success_rate >= 90
										? 'success'
										: analyticsSummary.success_rate >= 70
											? 'warning'
											: 'destructive'}
									class="text-lg"
								>
									{formatNumber(analyticsSummary.success_rate, 1)}%
								</Badge>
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
								{analyticsSummary.sentiment.total}
								{m.assistants_analytics_analyzed()}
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
				<div class="grid gap-4 md:grid-cols-2">
					<!-- Cost Summary -->
					<Card>
						<CardHeader>
							<CardTitle>{m.assistants_analytics_costsummary()}</CardTitle>
							<CardDescription>{m.assistants_analytics_costsummarydesc()}</CardDescription>
						</CardHeader>
						<CardContent>
							<div class="grid gap-4 sm:grid-cols-2">
								<div>
									<div class="text-muted-foreground text-sm">{m.dashboard_totalcost()}</div>
									<div class="text-2xl font-bold">
										{formatCost(analyticsSummary.total_cost, analyticsSummary.currency)}
									</div>
								</div>
								<div>
									<div class="text-muted-foreground text-sm">{m.assistants_analytics_avgcostpercall()}</div>
									<div class="text-2xl font-bold">
										{formatCost(analyticsSummary.avg_cost, analyticsSummary.currency)}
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
								<div class="grid gap-3">
									{#each assistantCalls as call (call.id)}
										<Card>
											<CardContent class="p-4">
												<div class="flex items-start justify-between gap-3">
													<div class="min-w-0 flex-1">
														<div class="mb-1 flex items-center gap-2">
															{#if call.direction === CallDirection.OUTGOING}
																<Send class="text-success h-4 w-4 shrink-0" />
															{:else}
																<Inbox class="text-info h-4 w-4 shrink-0" />
															{/if}
															<p class="truncate font-medium">{call.called_number}</p>
														</div>
														<div class="text-muted-foreground flex flex-wrap items-center gap-2 text-sm">
															<span>{formatDuration(call.duration)}</span>
															{#if call.billed_cost}<span>• {formatCostMinor(call.billed_cost, call.currency)}</span
																>{/if}
														</div>
														<p class="text-muted-foreground mt-1 text-xs">
															{formatDate(call.created_at)}
														</p>
													</div>
													<div class="flex flex-col items-end gap-2">
														<Badge variant={getStatusBadgeVariant(call.status)}>
															{callStatusLabel(call.status)}
														</Badge>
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
																<Send class="text-success h-4 w-4" />
																<span>{m.calls_direction_outgoing()}</span>
															{:else}
																<Inbox class="text-info h-4 w-4" />
																<span>{m.calls_direction_incoming()}</span>
															{/if}
														</div>
													</TableCell>
													<TableCell>
														<span class="font-medium">{call.called_number}</span>
													</TableCell>
													<TableCell>{formatDuration(call.duration)}</TableCell>
													<TableCell
														>{call.billed_cost ? formatCostMinor(call.billed_cost, call.currency) : '-'}</TableCell
													>
													<TableCell>
														<Badge variant={getStatusBadgeVariant(call.status)}>{callStatusLabel(call.status)}</Badge>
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

<!-- Unsaved Changes Dialog -->
<Dialog
	open={showUnsavedDialog}
	title={m.common_unsavedchanges_title()}
	onOpenChange={(open) => {
		if (!open) cancelNavigation();
	}}
>
	<p class="text-muted-foreground mb-6">{m.common_unsavedchanges_description()}</p>
	<div class="flex justify-end gap-2">
		<Button variant="outline" onclick={cancelNavigation}>
			{m.common_unsavedchanges_keep()}
		</Button>
		<Button variant="destructive" onclick={discardChangesAndNavigate}>
			{m.common_unsavedchanges_discard()}
		</Button>
	</div>
</Dialog>

<!-- Delete Confirmation Dialog -->
<ConfirmDialog
	bind:open={showDeleteDialog}
	title={m.assistants_deleteassistanttitle()}
	description={m.assistants_confirmdelete()}
	loading={isDeleting}
	onConfirm={confirmDelete}
/>
