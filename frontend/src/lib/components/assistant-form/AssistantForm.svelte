<script lang="ts">
	import { scrollBehavior } from '#lib/motion.js';
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { onDestroy, onMount, tick, type Snippet } from 'svelte';
	import { translateKey } from '#lib/i18n/lookups-dashboard.js';
	import { DEFAULT_AMPLUA, type YandexAmpluaType } from '#lib/data/voice-amplua.js';
	import {
		listConnections,
		listDocuments,
		listMcpConnections,
		listProviders,
		uploadDocument
	} from '#lib/api/generated/index.js';
	import type {
		IntegrationConnectionResponse as IntegrationConnection,
		IntegrationProviderSchema as IntegrationProviderInfo,
		KnowledgeDocumentResponse as KnowledgeDocument,
		McpConnectionResponse as McpConnection
	} from '#lib/api/generated/index.js';
	import { integrationStatusLabel } from '#lib/i18n/lookups-dashboard.js';
	import { ASSISTANT_ROLES } from '#lib/data/assistant-roles.js';
	import { toast } from 'svelte-sonner';
	import { FileDropZone } from '#lib/components/ui/file-drop-zone/index.js';
	import {
		IntegrationStatus,
		KNOWLEDGE_ACCEPTED_FILES,
		KNOWLEDGE_MAX_FILE_SIZE,
		KNOWLEDGE_MAX_UPLOAD_FILES,
		MAX_TRANSCRIPT_EMAIL_RECIPIENTS
	} from '#lib/constants.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { PhoneInput } from '#lib/components/ui/phone-input/index.js';
	import { Field } from '#lib/components/ui/field/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { VoiceStudio } from '#lib/components/voice-studio/index.js';
	import { MarkdownEditor } from '#lib/components/ui/markdown-editor/index.js';
	import { Alert } from '#lib/components/ui/alert/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { LoadError } from '#lib/components/ui/load-error/index.js';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';

	import { Switch } from '#lib/components/ui/switch/index.js';
	import { EmailListInput } from '#lib/components/ui/email-list-input/index.js';
	import { DEFAULT_VOICE, type VoiceType } from '#lib/constants.js';
	import { toggleBuiltinTool } from './helpers';
	import { isValidE164 } from '#lib/utils/index.js';
	import { DisclosureButton } from '#lib/components/ui/disclosure-button/index.js';
	import { Plus, FileText, Plug, Server } from '@lucide/svelte';

	let {
		name = $bindable(''),
		description = $bindable(''),
		systemPrompt = $bindable(''),
		voice = $bindable(DEFAULT_VOICE),
		amplua = $bindable<YandexAmpluaType>(DEFAULT_AMPLUA),
		sendFirstMessage = $bindable(true),
		firstMessage = $bindable(''),
		enabledBuiltinTools = $bindable<string[]>([]),
		recordingEnabled = $bindable(true),
		recordingConsentMessage = $bindable(''),
		transcriptEmails = $bindable<string[]>([]),
		transcriptEmailDraft = $bindable(''),
		forwardPhoneNumber = $bindable(''),
		selectedKnowledgeDocIds = $bindable<string[]>([]),
		selfImproveEnabled = $bindable(false),
		showAdvanced = $bindable(false),
		selectedIntegrationConnectionIds = $bindable<string[] | null>(null),
		selectedMcpConnectionIds = $bindable<string[] | null>(null),
		selectedRoleKey = undefined,
		disabled = false,
		profileSlot = undefined,
		hiredAtLabel = undefined
	}: {
		name: string;
		description: string;
		systemPrompt: string;
		voice: VoiceType;
		amplua: YandexAmpluaType;
		sendFirstMessage: boolean;
		firstMessage: string;
		enabledBuiltinTools: string[];
		recordingEnabled: boolean;
		recordingConsentMessage: string;
		transcriptEmails: string[];
		transcriptEmailDraft?: string;
		forwardPhoneNumber: string;
		selectedKnowledgeDocIds: string[];
		selfImproveEnabled: boolean;
		showAdvanced?: boolean;
		selectedIntegrationConnectionIds: string[] | null;
		selectedMcpConnectionIds: string[] | null;
		selectedRoleKey?: string;
		disabled?: boolean;
		profileSlot?: Snippet;
		hiredAtLabel?: string;
	} = $props();

	let isLoadingKnowledge = $state(false);
	let knowledgeFailed = $state(false);
	let isUploadingKnowledge = $state(false);
	const knowledgeUploadController = new AbortController();
	onDestroy(() => knowledgeUploadController.abort());
	let availableKnowledgeDocs = $state<KnowledgeDocument[]>([]);
	let isLoadingIntegrations = $state(false);
	let integrationsFailed = $state(false);
	let availableIntegrationConnections = $state<IntegrationConnection[]>([]);
	let availableIntegrationProviders = $state<IntegrationProviderInfo[]>([]);
	let useAllIntegrations = $derived(selectedIntegrationConnectionIds === null);
	let isLoadingMcp = $state(false);
	let mcpFailed = $state(false);
	let availableMcpConnections = $state<McpConnection[]>([]);
	let useAllMcp = $derived(selectedMcpConnectionIds === null);
	let hasPromptPlaceholders = $derived(systemPrompt.includes('ЗАПОЛНИТЕ'));

	let recommendedProviders = $derived(
		ASSISTANT_ROLES.find((r) => r.backendKey === selectedRoleKey)?.recommendedProviders ?? []
	);
	let recommendedProviderSet = $derived(new Set(recommendedProviders));
	let sortedIntegrationConnections = $derived.by(() => {
		if (recommendedProviders.length === 0) return availableIntegrationConnections;
		const priority = new Map(recommendedProviders.map((p, i) => [p, i]));
		return [...availableIntegrationConnections]
			.map((c, i) => ({ c, originalIdx: i }))
			.sort((a, b) => {
				const pa = priority.get(a.c.provider) ?? Number.POSITIVE_INFINITY;
				const pb = priority.get(b.c.provider) ?? Number.POSITIVE_INFINITY;
				if (pa !== pb) return pa - pb;
				return a.originalIdx - b.originalIdx;
			})
			.map((x) => x.c);
	});

	type KnowledgeItem = { id: string; name: string; data: KnowledgeDocument };

	let knowledgeItems = $derived<KnowledgeItem[]>(
		[...availableKnowledgeDocs.map((d) => ({ id: d.id, name: d.original_filename, data: d }))].sort((a, b) =>
			a.name.localeCompare(b.name)
		)
	);

	let nameError = $state('');
	let systemPromptError = $state('');
	let emailInput: EmailListInput | undefined = $state();
	let firstMessageError = $state('');
	let recordingConsentError = $state('');
	let forwardNumberError = $state('');
	let knowledgeUploadError = $state('');

	$effect(() => {
		if (name.trim()) nameError = '';
	});
	$effect(() => {
		if ([...systemPrompt.trim()].length >= 10) systemPromptError = '';
	});
	$effect(() => {
		if (!sendFirstMessage || firstMessage.trim()) firstMessageError = '';
	});
	$effect(() => {
		if (forwardNumberError && isValidE164(forwardPhoneNumber)) forwardNumberError = '';
	});
	$effect(() => {
		if (!isUploadingKnowledge) knowledgeUploadError = '';
	});

	async function handleKnowledgeUpload(files: File[]) {
		const { signal } = knowledgeUploadController;
		if (disabled || isUploadingKnowledge || signal.aborted) return;
		isUploadingKnowledge = true;
		const failed: string[] = [];
		for (const file of files) {
			try {
				const doc = await uploadDocument({ body: { file }, signal, throwOnError: true });
				if (signal.aborted) return;
				availableKnowledgeDocs = [doc, ...availableKnowledgeDocs];
				selectedKnowledgeDocIds = [...selectedKnowledgeDocIds, doc.id];
			} catch (err) {
				if (signal.aborted) return;
				console.error('Knowledge upload failed:', err);
				failed.push(file.name);
			}
		}
		isUploadingKnowledge = false;
		const uploaded = files.length - failed.length;
		if (uploaded > 0) {
			toast.success(
				m.toasts_documentsuploaded({
					count: uploaded,
					label: uploaded === 1 ? m.common_document() : m.common_documents()
				})
			);
		}
		if (failed.length > 0) {
			toast.error(
				m.toasts_uploadfaileddetails({
					count: failed.length,
					label: failed.length === 1 ? m.common_file() : m.common_files(),
					names: failed.join(', ')
				})
			);
		}
	}

	export async function loadKnowledgeDocuments() {
		isLoadingKnowledge = true;
		try {
			const docsResponse = await listDocuments({ query: { page: 1, page_size: 100 }, throwOnError: true });
			availableKnowledgeDocs = docsResponse.items;
			knowledgeFailed = false;
		} catch (err) {
			console.error('Failed to load knowledge documents:', err);
			knowledgeFailed = true;
		} finally {
			isLoadingKnowledge = false;
		}
	}

	export async function loadIntegrations() {
		isLoadingIntegrations = true;
		integrationsFailed = false;
		try {
			const [connectionsResponse, providersResponse] = await Promise.all([
				listConnections({ throwOnError: true }),
				listProviders({ throwOnError: true })
			]);
			availableIntegrationConnections = connectionsResponse.items;
			availableIntegrationProviders = providersResponse.items;
		} catch (err) {
			console.error('Failed to load integrations:', err);
			integrationsFailed = true;
		} finally {
			isLoadingIntegrations = false;
		}
	}

	export async function loadMcpConnections() {
		isLoadingMcp = true;
		mcpFailed = false;
		try {
			const response = await listMcpConnections({ throwOnError: true });
			availableMcpConnections = response.items;
		} catch (err) {
			console.error('Failed to load MCP servers:', err);
			mcpFailed = true;
		} finally {
			isLoadingMcp = false;
		}
	}

	onMount(() => {
		loadKnowledgeDocuments();
		loadIntegrations();
		loadMcpConnections();
	});

	function providerLabel(providerKey: string): string {
		const provider = availableIntegrationProviders.find((p) => p.provider === providerKey);
		return provider ? translateKey(provider.name_i18n_key) : providerKey;
	}

	function toggleAllMcp(checked: boolean) {
		if (!checked && mcpFailed) return;
		selectedMcpConnectionIds = checked ? null : availableMcpConnections.map((c) => c.id);
	}

	function toggleMcpConnection(connectionId: string) {
		const current = selectedMcpConnectionIds ?? [];
		selectedMcpConnectionIds = current.includes(connectionId)
			? current.filter((id) => id !== connectionId)
			: [...current, connectionId];
	}

	function toggleAllIntegrations(checked: boolean) {
		if (!checked && integrationsFailed) return;
		if (checked) {
			selectedIntegrationConnectionIds = null;
		} else {
			selectedIntegrationConnectionIds = availableIntegrationConnections
				.filter((c) => c.status === IntegrationStatus.ACTIVE)
				.map((c) => c.id);
		}
	}

	function toggleIntegrationConnection(connectionId: string) {
		const current = selectedIntegrationConnectionIds ?? [];
		if (current.includes(connectionId)) {
			selectedIntegrationConnectionIds = current.filter((id) => id !== connectionId);
		} else {
			selectedIntegrationConnectionIds = [...current, connectionId];
		}
	}

	function handleToggleBuiltinTool(toolId: string) {
		enabledBuiltinTools = toggleBuiltinTool(toolId, enabledBuiltinTools);
	}

	export function inspect(): { issues: Record<string, string>; warnings: string[] } {
		const issues: Record<string, string> = {};
		if (!name.trim()) issues.name = m.assistants_form_namerequired();
		if ([...systemPrompt.trim()].length < 10) issues.system_prompt = m.assistants_form_instructionstooshort();
		if (sendFirstMessage && !firstMessage.trim()) issues.first_message = m.assistants_form_firstmessagerequired();
		if (recordingEnabled && !recordingConsentMessage.trim())
			issues.recording_consent_message = m.assistants_form_consentmessagerequired();
		if (enabledBuiltinTools.includes('transfer') && !isValidE164(forwardPhoneNumber))
			issues.forward_phone_number = m.assistants_form_forwardnumberrequired();
		if (isUploadingKnowledge) issues.knowledge_documents = m.assistants_form_knowledgeuploadpending();
		const warnings: string[] = [];
		if (hasPromptPlaceholders) warnings.push(m.assistants_form_promptplaceholderwarning());
		if (transcriptEmailDraft.trim()) warnings.push(m.assistants_form_pendingemailreview());
		if (isLoadingIntegrations || isLoadingMcp || isLoadingKnowledge)
			warnings.push(m.assistants_form_configurationloading());
		if (knowledgeFailed || integrationsFailed || mcpFailed) warnings.push(m.errors_failedtoloaddata());
		return { issues, warnings };
	}

	export async function validate(): Promise<boolean> {
		if (transcriptEmailDraft.trim()) {
			showAdvanced = true;
			await tick();
		}
		const emailsValid = emailInput?.validate() ?? true;
		const { issues } = inspect();
		nameError = issues.name ?? '';
		systemPromptError = issues.system_prompt ?? '';
		firstMessageError = issues.first_message ?? '';
		recordingConsentError = issues.recording_consent_message ?? '';
		forwardNumberError = issues.forward_phone_number ?? '';
		knowledgeUploadError = issues.knowledge_documents ?? '';

		const hasError = !emailsValid || Object.keys(issues).length > 0;
		if (hasError) {
			await tick();
			const el = document.querySelector('[aria-invalid="true"], [data-invalid="true"]') as HTMLElement;
			el?.scrollIntoView({ behavior: scrollBehavior(), block: 'center' });
			el?.focus();
		}
		return !hasError;
	}
</script>

<Card>
	<CardHeader class="flex-row items-center gap-4 space-y-0 pointer-coarse:items-start">
		{#if profileSlot}
			<div class="shrink-0">
				{@render profileSlot()}
			</div>
		{/if}
		<div class="flex flex-1 flex-col space-y-1.5" class:min-h-16={!!profileSlot} class:justify-center={!!profileSlot}>
			<CardTitle>{m.assistants_form_basicinfo()}</CardTitle>
			{#if hiredAtLabel}<CardDescription>{hiredAtLabel}</CardDescription>{/if}
		</div>
	</CardHeader>
	<CardContent class="space-y-4">
		<Field label={m.assistants_form_name()} required error={nameError}>
			{#snippet control(props)}
				<Input
					{...props}
					placeholder={m.assistants_form_nameplaceholder()}
					bind:value={name}
					enterkeyhint="next"
					{disabled}
				/>
			{/snippet}
		</Field>
		<Field label={m.assistants_form_description()}>
			{#snippet control(props)}
				<Input
					{...props}
					placeholder={m.assistants_form_descriptionplaceholder()}
					bind:value={description}
					{disabled}
				/>
			{/snippet}
		</Field>
	</CardContent>
</Card>

<Card>
	<CardHeader>
		<CardTitle>{m.assistants_form_voice()}</CardTitle>
	</CardHeader>
	<CardContent>
		<VoiceStudio bind:voice bind:amplua bind:greeting={firstMessage} {disabled} />
	</CardContent>
</Card>

<Card>
	<CardHeader>
		<CardTitle>{m.assistants_form_systemprompt()}</CardTitle>
	</CardHeader>
	<CardContent class="space-y-3">
		{#if hasPromptPlaceholders}
			<Alert variant="warning">{m.assistants_form_promptplaceholderwarning()}</Alert>
		{/if}
		<Field error={systemPromptError}>
			{#snippet control(props)}
				<div
					id={props.id}
					aria-describedby={props['aria-describedby']}
					data-invalid={props.invalid || undefined}
					role="group"
					aria-label={m.assistants_form_systemprompt()}
					tabindex="-1"
				>
					<MarkdownEditor
						bind:value={systemPrompt}
						placeholder={m.assistants_form_systempromptplaceholder()}
						{disabled}
					/>
				</div>
			{/snippet}
		</Field>
	</CardContent>
</Card>

<Card>
	<CardHeader>
		<CardTitle>{m.assistants_form_firstmessage()}</CardTitle>
	</CardHeader>
	<CardContent class="space-y-4">
		<div class="flex items-center gap-3">
			<Switch
				id="sendFirstMessage"
				bind:checked={sendFirstMessage}
				{disabled}
				aria-label={m.assistants_form_sendfirstmessage()}
				onchange={(checked) => {
					if (checked && !firstMessage.trim()) {
						firstMessage = m.assistants_form_firstmessageplaceholder();
					}
					if (!checked) {
						firstMessageError = '';
					}
				}}
			/>
			<Label for="sendFirstMessage" class="cursor-pointer">{m.assistants_form_sendfirstmessage()}</Label>
		</div>
		{#if sendFirstMessage}
			<Field label={m.assistants_form_message()} required error={firstMessageError}>
				{#snippet control(props)}
					<Input
						{...props}
						placeholder={m.assistants_form_firstmessageplaceholder()}
						bind:value={firstMessage}
						{disabled}
					/>
				{/snippet}
			</Field>
		{/if}
	</CardContent>
</Card>

<Card>
	<CardHeader>
		<CardTitle>{m.assistants_form_recording()}</CardTitle>
	</CardHeader>
	<CardContent>
		<div class="space-y-4">
			<div class="flex items-center gap-3">
				<Switch
					id="recordingEnabled"
					bind:checked={recordingEnabled}
					{disabled}
					aria-label={m.assistants_form_enablerecording()}
					onchange={(checked) => {
						if (checked && !recordingConsentMessage.trim()) {
							recordingConsentMessage = m.assistants_form_recordingconsentmessageplaceholder();
						}
						if (!checked) {
							recordingConsentError = '';
						}
					}}
				/>
				<Label for="recordingEnabled" class="cursor-pointer">
					{m.assistants_form_enablerecording()}
				</Label>
			</div>

			{#if recordingEnabled}
				<Field label={m.assistants_form_recordingconsentmessage()} required error={recordingConsentError}>
					{#snippet control(props)}
						<Input
							{...props}
							placeholder={m.assistants_form_recordingconsentmessageplaceholder()}
							bind:value={recordingConsentMessage}
							{disabled}
							oninput={() => (recordingConsentError = '')}
						/>
					{/snippet}
				</Field>
			{/if}
		</div>
	</CardContent>
</Card>

<Card>
	<CardHeader>
		<CardTitle>{m.assistants_form_transfertool()}</CardTitle>
	</CardHeader>
	<CardContent>
		<div class="space-y-4">
			<div class="flex items-center gap-3">
				<Switch
					id="transferEnabled"
					checked={enabledBuiltinTools.includes('transfer')}
					onchange={() => handleToggleBuiltinTool('transfer')}
					{disabled}
					aria-label={m.assistants_form_transferenable()}
				/>
				<Label for="transferEnabled" class="cursor-pointer">{m.assistants_form_transferenable()}</Label>
			</div>

			{#if enabledBuiltinTools.includes('transfer')}
				<Field
					label={m.assistants_form_forwardnumber()}
					required
					error={forwardNumberError}
					hint={m.assistants_form_forwardnumberhelp()}
				>
					{#snippet control(props)}
						<PhoneInput
							{...props}
							placeholder={m.common_phone_placeholder()}
							bind:value={forwardPhoneNumber}
							{disabled}
						/>
					{/snippet}
				</Field>
			{/if}
		</div>
	</CardContent>
</Card>

<Card>
	<CardHeader>
		<CardTitle>{m.assistants_knowledge_title()}</CardTitle>
		<CardDescription>{m.assistants_knowledge_description()}</CardDescription>
	</CardHeader>
	<CardContent>
		{#if isLoadingKnowledge && !knowledgeFailed}
			<div class="flex items-center justify-center py-4">
				<Spinner size="sm" />
			</div>
		{:else}
			<div class="space-y-4">
				{#if !disabled}
					<Field error={knowledgeUploadError}>
						{#snippet control(props)}
							<div
								id={props.id}
								aria-describedby={props['aria-describedby']}
								data-invalid={props.invalid || undefined}
								role="group"
								aria-label={m.assistants_knowledge_title()}
								tabindex="-1"
							>
								<FileDropZone
									accept={KNOWLEDGE_ACCEPTED_FILES}
									multiple
									filled
									label={m.knowledge_dropfileshere()}
									hint={m.knowledge_supportedformats()}
									rejectedText={m.common_unsupported_file_type()}
									maxFiles={KNOWLEDGE_MAX_UPLOAD_FILES}
									maxFilesText={m.common_max_files_exceeded({ max: KNOWLEDGE_MAX_UPLOAD_FILES })}
									maxSize={KNOWLEDGE_MAX_FILE_SIZE}
									maxSizeText={m.common_file_too_large({ maxMb: 20 })}
									loading={isUploadingKnowledge}
									loadingText={m.knowledge_uploading()}
									onupload={handleKnowledgeUpload}
								/>
							</div>
						{/snippet}
					</Field>
				{/if}

				{#if knowledgeFailed}
					<LoadError onRetry={loadKnowledgeDocuments} retrying={isLoadingKnowledge} />
				{:else if availableKnowledgeDocs.length > 0}
					<div class="bg-muted/30 max-h-64 space-y-1 overflow-y-auto rounded-xl p-2">
						{#each knowledgeItems as item (item.id)}
							{@const switchId = `kb-toggle-${item.id}`}
							{@const isChecked = selectedKnowledgeDocIds.includes(item.id)}
							<div
								class="hover:bg-muted/50 flex items-center justify-between gap-3 rounded-full px-3 py-1.5 transition-colors"
							>
								<label for={switchId} class="flex min-w-0 flex-1 cursor-pointer items-center gap-2">
									<FileText class="text-info-700 h-4 w-4 shrink-0" />
									<span class="truncate text-sm">{item.name}</span>
								</label>
								<Switch
									id={switchId}
									checked={isChecked}
									onchange={(next) => {
										selectedKnowledgeDocIds = next
											? [...selectedKnowledgeDocIds, item.id]
											: selectedKnowledgeDocIds.filter((id) => id !== item.id);
									}}
									{disabled}
									aria-label={item.name}
								/>
							</div>
						{/each}
					</div>
				{/if}

				<Button variant="outline" size="sm" href="/dashboard/knowledge" class="w-full">
					<Plus class="h-4 w-4" />
					{m.assistants_knowledge_manage()}
				</Button>
			</div>
		{/if}
	</CardContent>
</Card>

<h2>
	<DisclosureButton
		label={m.assistants_form_advancedoptions()}
		variant="card"
		expanded={showAdvanced}
		onclick={() => (showAdvanced = !showAdvanced)}
		{disabled}
	/>
</h2>

{#if showAdvanced}
	<Card>
		<CardHeader>
			<CardTitle>{m.assistants_form_selfimprove()}</CardTitle>
			<CardDescription>{m.assistants_form_selfimprovedesc()}</CardDescription>
		</CardHeader>
		<CardContent>
			<div class="flex items-center gap-3">
				<Switch
					id="selfImproveEnabled"
					bind:checked={selfImproveEnabled}
					{disabled}
					aria-label={m.assistants_form_selfimproveenabled()}
				/>
				<Label for="selfImproveEnabled" class="cursor-pointer">
					{m.assistants_form_selfimproveenabled()}
				</Label>
			</div>
		</CardContent>
	</Card>

	<Card>
		<CardHeader>
			<CardTitle>{m.assistants_form_transcriptemails()}</CardTitle>
			<CardDescription>{m.assistants_form_transcriptemailsdesc()}</CardDescription>
		</CardHeader>
		<CardContent>
			<EmailListInput
				bind:this={emailInput}
				emails={transcriptEmails}
				bind:draft={transcriptEmailDraft}
				onchange={(emails) => (transcriptEmails = emails)}
				maxEmails={MAX_TRANSCRIPT_EMAIL_RECIPIENTS}
				placeholder={m.assistants_form_transcriptemailplaceholder()}
				helpText={m.assistants_form_transcriptemailhelp()}
				{disabled}
			/>
		</CardContent>
	</Card>

	<Card>
		<CardHeader>
			<CardTitle>{m.integrations_title()}</CardTitle>
			<CardDescription>{m.assistants_form_integrationsdesc()}</CardDescription>
		</CardHeader>
		<CardContent class="space-y-6">
			<section class="space-y-3" aria-labelledby="assistant-integrations-heading">
				<h3 id="assistant-integrations-heading" class="text-sm font-medium">{m.integrations_catalog_title()}</h3>
				{#if isLoadingIntegrations}
					<div class="flex items-center justify-center py-4">
						<Spinner size="sm" />
					</div>
				{:else}
					<div class="space-y-4">
						<div class="flex items-center gap-3">
							<Switch
								id="useAllIntegrations"
								checked={useAllIntegrations}
								onchange={(checked) => toggleAllIntegrations(checked)}
								disabled={disabled || integrationsFailed}
								aria-label={m.assistants_form_integrationsuseall()}
							/>
							<Label for="useAllIntegrations" class="cursor-pointer">
								{m.assistants_form_integrationsuseall()}
							</Label>
						</div>

						{#if integrationsFailed}
							<LoadError onRetry={() => loadIntegrations()} retrying={isLoadingIntegrations} />
						{:else if availableIntegrationConnections.length === 0}
							<div class="text-muted-foreground bg-muted/30 rounded-xl p-3 text-center text-sm">
								{m.assistants_form_integrationsnone()}
							</div>
						{:else if !useAllIntegrations}
							<div class="bg-muted/30 max-h-64 space-y-1 overflow-y-auto rounded-xl p-2">
								{#each sortedIntegrationConnections as connection (connection.id)}
									{@const switchId = `integration-toggle-${connection.id}`}
									<div
										class="hover:bg-muted/50 flex items-center justify-between gap-3 rounded-full px-3 py-1.5 transition-colors"
									>
										<label for={switchId} class="flex min-w-0 flex-1 cursor-pointer items-center gap-2">
											<Plug class="text-primary h-4 w-4 shrink-0" />
											<div class="min-w-0">
												<div class="flex items-center gap-2">
													<span class="truncate text-sm">{connection.display_name}</span>
													{#if recommendedProviderSet.has(connection.provider)}
														<span
															class="bg-primary/10 text-primary inline-flex shrink-0 items-center rounded-full px-2 py-0.5 text-[10px] font-medium tracking-wide uppercase"
														>
															{m.assistants_form_integrationsrecommended()}
														</span>
													{/if}
												</div>
												<div class="text-muted-foreground truncate text-xs">
													{providerLabel(connection.provider)} • {integrationStatusLabel(connection.status)}
												</div>
											</div>
										</label>
										<Switch
											id={switchId}
											checked={(selectedIntegrationConnectionIds ?? []).includes(connection.id)}
											onchange={() => toggleIntegrationConnection(connection.id)}
											disabled={disabled || connection.status !== IntegrationStatus.ACTIVE}
											aria-label={connection.display_name}
										/>
									</div>
								{/each}
							</div>
						{/if}
					</div>
				{/if}
			</section>
			<section class="space-y-3 border-t pt-6" aria-labelledby="assistant-mcp-heading">
				<h3 id="assistant-mcp-heading" class="text-sm font-medium">{m.assistants_form_mcpserverstitle()}</h3>
				{#if isLoadingMcp}
					<div class="flex items-center justify-center py-4">
						<Spinner size="sm" />
					</div>
				{:else}
					<div class="space-y-4">
						<div class="flex items-center gap-3">
							<Switch
								id="useAllMcp"
								checked={useAllMcp}
								onchange={(checked) => toggleAllMcp(checked)}
								disabled={disabled || mcpFailed}
								aria-label={m.assistants_form_mcpserversuseall()}
							/>
							<Label for="useAllMcp" class="cursor-pointer">
								{m.assistants_form_mcpserversuseall()}
							</Label>
						</div>

						{#if mcpFailed}
							<LoadError onRetry={() => loadMcpConnections()} retrying={isLoadingMcp} />
						{:else if availableMcpConnections.length === 0}
							<div class="text-muted-foreground bg-muted/30 rounded-xl p-3 text-center text-sm">
								{m.assistants_form_mcpserversnone()}
							</div>
						{:else if !useAllMcp}
							<div class="bg-muted/30 max-h-64 space-y-1 overflow-y-auto rounded-xl p-2">
								{#each availableMcpConnections as connection (connection.id)}
									{@const switchId = `mcp-toggle-${connection.id}`}
									<div
										class="hover:bg-muted/50 flex items-center justify-between gap-3 rounded-full px-3 py-1.5 transition-colors"
									>
										<label for={switchId} class="flex min-w-0 flex-1 cursor-pointer items-center gap-2">
											<Server class="text-primary h-4 w-4 shrink-0" />
											<div class="min-w-0">
												<div class="truncate text-sm">{connection.display_name}</div>
												<div class="text-muted-foreground truncate text-xs">{connection.server_url}</div>
											</div>
										</label>
										<Switch
											id={switchId}
											checked={(selectedMcpConnectionIds ?? []).includes(connection.id)}
											onchange={() => toggleMcpConnection(connection.id)}
											{disabled}
											aria-label={connection.display_name}
										/>
									</div>
								{/each}
							</div>
						{/if}
					</div>
				{/if}
			</section>
			<Button variant="outline" size="sm" href="/dashboard/integrations" class="w-full">
				<Plus class="h-4 w-4" />
				{m.assistants_form_integrationsmanage()}
			</Button>
		</CardContent>
	</Card>
{/if}
