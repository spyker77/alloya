<script lang="ts">
	import { scrollBehavior } from '$lib/motion';
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { onMount, tick, type Snippet } from 'svelte';
	import { translateKey } from '$lib/i18n/lookups-dashboard';
	import { DEFAULT_AMPLUA, type YandexAmpluaType } from '$lib/data/voice-amplua';
	import {
		listConnections,
		listDocuments,
		listMcpConnections,
		listProviders,
		uploadDocument
	} from '$lib/api/generated';
	import type {
		IntegrationConnectionResponse as IntegrationConnection,
		IntegrationProviderSchema as IntegrationProviderInfo,
		KnowledgeDocumentResponse as KnowledgeDocument,
		McpConnectionResponse as McpConnection
	} from '$lib/api/generated';
	import { integrationStatusLabel } from '$lib/i18n/lookups-dashboard';
	import { ASSISTANT_ROLES } from '$lib/data/assistant-roles';
	import { toast } from 'svelte-sonner';
	import { FileDropZone } from '$lib/components/ui/file-drop-zone';
	import { KNOWLEDGE_ACCEPTED_FILES, KNOWLEDGE_MAX_FILE_SIZE, KNOWLEDGE_MAX_UPLOAD_FILES } from '$lib/constants';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { PhoneInput } from '$lib/components/ui/phone-input';
	import { Field } from '$lib/components/ui/field';
	import { Label } from '$lib/components/ui/label';
	import { VoiceStudio } from '$lib/components/voice-studio';
	import { MarkdownEditor } from '$lib/components/ui/markdown-editor';
	import { Alert } from '$lib/components/ui/alert';
	import { Spinner } from '$lib/components/ui/spinner';
	import { LoadError } from '$lib/components/ui/load-error';
	import { auth } from '$lib/stores/auth.svelte';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';

	import { Switch } from '$lib/components/ui/switch';
	import { EmailListInput } from '$lib/components/ui/email-list-input';
	import { DEFAULT_VOICE, type VoiceType } from '$lib/constants';
	import { toggleBuiltinTool } from './helpers';
	import { isValidE164 } from '$lib/utils';
	import { Plus, FileText, ChevronDown, Plug, Server } from 'lucide-svelte';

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
		forwardPhoneNumber = $bindable(''),
		selectedKnowledgeDocIds = $bindable<string[]>([]),
		selfImproveEnabled = $bindable(false),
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
		forwardPhoneNumber: string;
		selectedKnowledgeDocIds: string[];
		selfImproveEnabled: boolean;
		selectedIntegrationConnectionIds: string[] | null;
		selectedMcpConnectionIds: string[] | null;
		selectedRoleKey?: string;
		disabled?: boolean;
		profileSlot?: Snippet;
		hiredAtLabel?: string;
	} = $props();

	// Internal state
	let showAdvanced = $state(false);
	let isLoadingKnowledge = $state(false);
	let isUploadingKnowledge = $state(false);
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
	let canManageWorkspace = $derived(auth.activeRole === 'owner' || auth.activeRole === 'admin');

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

	// Validation error state
	let nameError = $state('');
	let firstMessageError = $state('');
	let recordingConsentError = $state('');
	let forwardNumberError = $state('');
	// PhoneInput owns its oninput, so clear the forward-number error reactively once it becomes valid.
	$effect(() => {
		if (forwardNumberError && isValidE164(forwardPhoneNumber)) forwardNumberError = '';
	});

	async function handleKnowledgeUpload(files: File[]) {
		isUploadingKnowledge = true;
		const failed: string[] = [];
		for (const file of files) {
			try {
				const doc = await uploadDocument({ body: { file }, throwOnError: true });
				availableKnowledgeDocs = [doc, ...availableKnowledgeDocs];
				selectedKnowledgeDocIds = [...selectedKnowledgeDocIds, doc.id];
			} catch (err) {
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
		} catch (err) {
			console.error('Failed to load knowledge documents:', err);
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
		if (!checked && integrationsFailed) return; // see toggleAllMcp — [] is a deny-all, not "none loaded"
		if (checked) {
			selectedIntegrationConnectionIds = null;
		} else {
			selectedIntegrationConnectionIds = availableIntegrationConnections
				.filter((c) => c.status === 'active')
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

	export async function validate(): Promise<boolean> {
		nameError = name.trim() ? '' : m.assistants_form_namerequired();
		firstMessageError = sendFirstMessage && !firstMessage.trim() ? m.assistants_form_firstmessagerequired() : '';
		recordingConsentError =
			recordingEnabled && !recordingConsentMessage.trim() ? m.assistants_form_consentmessagerequired() : '';
		forwardNumberError =
			enabledBuiltinTools.includes('transfer') && !isValidE164(forwardPhoneNumber)
				? m.assistants_form_forwardnumberrequired()
				: '';

		const hasError = !!(nameError || firstMessageError || recordingConsentError || forwardNumberError);
		if (hasError) {
			await tick();
			const el = document.querySelector('[aria-invalid="true"]') as HTMLElement;
			el?.scrollIntoView({ behavior: scrollBehavior(), block: 'center' });
			el?.focus();
		}
		return !hasError;
	}
</script>

<!-- Basic Info -->
<Card>
	<!--
		Avatar lives in the card header next to the title — it's the card's
		identity badge, not a form field. CardHeader's default ``flex-col
		space-y-1.5`` is overridden to ``flex-row items-start gap-4`` so the
		avatar sits beside the title/description stack. On mobile the avatar
		still fits at ``lg`` (64px) without overflow.
	-->
	<CardHeader class="flex-row items-center gap-4 space-y-0">
		{#if profileSlot}
			<div class="shrink-0">
				{@render profileSlot()}
			</div>
		{/if}
		<div class="flex flex-1 flex-col space-y-1.5">
			<CardTitle>{m.assistants_form_basicinfo()}</CardTitle>
			<CardDescription>
				{hiredAtLabel ?? m.assistants_form_basicinfodesc()}
			</CardDescription>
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
					oninput={() => (nameError = '')}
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

<!-- Voice -->
<Card>
	<CardHeader>
		<CardTitle>{m.assistants_form_voice()}</CardTitle>
		<CardDescription>{m.assistants_form_voicedesc()}</CardDescription>
	</CardHeader>
	<CardContent>
		<VoiceStudio bind:voice bind:amplua greeting={firstMessage} {disabled} />
	</CardContent>
</Card>

<!-- System Prompt -->
<Card>
	<CardHeader>
		<CardTitle>{m.assistants_form_systemprompt()}</CardTitle>
		<CardDescription>{m.assistants_form_systempromptdesc()}</CardDescription>
	</CardHeader>
	<CardContent class="space-y-3">
		{#if hasPromptPlaceholders}
			<Alert variant="warning">{m.assistants_form_promptplaceholderwarning()}</Alert>
		{/if}
		<MarkdownEditor bind:value={systemPrompt} placeholder={m.assistants_form_systempromptplaceholder()} {disabled} />
	</CardContent>
</Card>

<!-- Greeting -->
<Card>
	<CardHeader>
		<CardTitle>{m.assistants_form_firstmessage()}</CardTitle>
		<CardDescription>{m.assistants_form_firstmessagedesc()}</CardDescription>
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
						oninput={() => (firstMessageError = '')}
					/>
				{/snippet}
			</Field>
		{/if}
	</CardContent>
</Card>

<!-- Recording -->
<Card>
	<CardHeader>
		<CardTitle>{m.assistants_form_recording()}</CardTitle>
		<CardDescription>{m.assistants_form_recordingdesc()}</CardDescription>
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

<!-- Transcript Emails -->
<Card>
	<CardHeader>
		<CardTitle>{m.assistants_form_transcriptemails()}</CardTitle>
		<CardDescription>{m.assistants_form_transcriptemailsdesc()}</CardDescription>
	</CardHeader>
	<CardContent>
		<EmailListInput
			emails={transcriptEmails}
			onchange={(emails) => (transcriptEmails = emails)}
			placeholder={m.assistants_form_transcriptemailplaceholder()}
			helpText={m.assistants_form_transcriptemailhelp()}
			{disabled}
		/>
	</CardContent>
</Card>

<!-- Transfer to human -->
<Card>
	<CardHeader>
		<CardTitle>{m.assistants_form_transfertool()}</CardTitle>
		<CardDescription>{m.assistants_form_transfertooldesc()}</CardDescription>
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

<!-- Knowledge -->
<Card>
	<CardHeader>
		<CardTitle>{m.assistants_knowledge_title()}</CardTitle>
		<CardDescription>{m.assistants_knowledge_description()}</CardDescription>
	</CardHeader>
	<CardContent>
		{#if isLoadingKnowledge}
			<div class="flex items-center justify-center py-4">
				<Spinner size="sm" />
			</div>
		{:else}
			<div class="space-y-4">
				{#if !disabled}
					<!-- Upload in place. Sending the user to the library first discarded a half-filled form
				     (the create page had no unsaved guard) and made the first assistant a round trip. -->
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
				{/if}

				{#if availableKnowledgeDocs.length > 0}
					<div class="bg-muted/30 max-h-64 space-y-1 overflow-y-auto rounded-xl p-2">
						{#each knowledgeItems as item (item.id)}
							{@const switchId = `kb-toggle-${item.id}`}
							{@const isChecked = selectedKnowledgeDocIds.includes(item.id)}
							<div
								class="hover:bg-muted/50 flex items-center justify-between gap-3 rounded-md px-2 py-1.5 transition-colors"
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
					<Plus class="mr-2 h-4 w-4" />
					{m.assistants_knowledge_manage()}
				</Button>
			</div>
		{/if}
	</CardContent>
</Card>

<!-- Advanced Options Toggle -->
<Card class={`transition-colors ${showAdvanced ? 'border-primary bg-primary/5 ring-primary/20 ring-2' : ''}`}>
	<button
		type="button"
		class="focus-visible:ring-primary/20 w-full border-0 bg-transparent p-0 text-left focus-visible:ring-2 focus-visible:outline-none"
		aria-expanded={showAdvanced}
		onclick={() => (showAdvanced = !showAdvanced)}
		{disabled}
	>
		<CardHeader class={disabled ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'}>
			<div class="flex items-center justify-between">
				<div class="min-w-0 flex-1 space-y-1.5">
					<CardTitle>{m.assistants_form_advancedoptions()}</CardTitle>
					<CardDescription>{m.assistants_form_advancedoptionsdesc()}</CardDescription>
				</div>
				<ChevronDown
					class="text-muted-foreground duration-fast ml-4 h-5 w-5 shrink-0 transition-transform {showAdvanced
						? 'rotate-180'
						: ''}"
				/>
			</div>
		</CardHeader>
	</button>
</Card>

{#if showAdvanced}
	<!-- Self-Learning -->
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

	<!-- Integrations -->
	<Card>
		<CardHeader>
			<CardTitle>{m.integrations_title()}</CardTitle>
			<CardDescription>{m.assistants_form_integrationsdesc()}</CardDescription>
		</CardHeader>
		<CardContent>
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
									class="hover:bg-muted/50 flex items-center justify-between gap-3 rounded-md px-2 py-1.5 transition-colors"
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
										disabled={disabled || connection.status !== 'active'}
										aria-label={connection.display_name}
									/>
								</div>
							{/each}
						</div>
					{/if}

					<Button variant="outline" size="sm" href="/dashboard/integrations" class="w-full">
						<Plus class="mr-2 h-4 w-4" />
						{m.assistants_form_integrationsmanage()}
					</Button>
				</div>
			{/if}
		</CardContent>
	</Card>

	<!-- MCP servers -->
	<Card>
		<CardHeader>
			<CardTitle>{m.assistants_form_mcpserverstitle()}</CardTitle>
			<CardDescription>{m.assistants_form_mcpserversdesc()}</CardDescription>
		</CardHeader>
		<CardContent>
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
									class="hover:bg-muted/50 flex items-center justify-between gap-3 rounded-md px-2 py-1.5 transition-colors"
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

					{#if canManageWorkspace}
						<Button variant="outline" size="sm" href="/dashboard/integrations" class="w-full">
							<Plus class="mr-2 h-4 w-4" />
							{m.assistants_form_mcpserversmanage()}
						</Button>
					{/if}
				</div>
			{/if}
		</CardContent>
	</Card>
{/if}
