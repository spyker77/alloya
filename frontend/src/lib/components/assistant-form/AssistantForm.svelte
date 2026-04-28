<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { tick, type Snippet } from 'svelte';
	import { translateKey } from '$lib/i18n/lookups.js';
	import { listConnections, listDocuments, listProviders, listSources } from '$lib/api/generated';
	import type {
		IntegrationConnectionResponse as IntegrationConnection,
		IntegrationProviderSchema as IntegrationProviderInfo,
		KnowledgeDocumentResponse as KnowledgeDocument,
		WebsiteSourceResponse as WebsiteSource
	} from '$lib/api/generated';
	import { integrationStatusLabel } from '$lib/i18n/lookups';
	import { ASSISTANT_ROLES } from '$lib/data/assistant-roles';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Textarea } from '$lib/components/ui/textarea';
	import { Slider } from '$lib/components/ui/slider';
	import { Select } from '$lib/components/ui/select';
	import { MarkdownEditor } from '$lib/components/ui/markdown-editor';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';

	import { Switch } from '$lib/components/ui/switch';
	import { EmailListInput } from '$lib/components/ui/email-list-input';
	import { VOICES } from '$lib/constants';
	import { toolsJsonExample, toggleBuiltinTool, validateToolsJson } from './helpers';
	import { formatDurationLong } from '$lib/utils';
	import { Plus, FileText, Globe, ChevronDown, Check, Plug } from 'lucide-svelte';

	let {
		name = $bindable(''),
		description = $bindable(''),
		systemPrompt = $bindable(''),
		llmModel = $bindable('gpt-realtime-1.5'),
		temperature = $bindable(0.7),
		vadMode = $bindable('medium'),
		silenceTimeoutSeconds = $bindable(30),
		maxDurationSeconds = $bindable(300),
		voice = $bindable('alloy'),
		sendFirstMessage = $bindable(true),
		firstMessage = $bindable(''),
		toolsJson = $bindable(''),
		enabledBuiltinTools = $bindable<string[]>([]),
		voicemailDetection = $bindable(false),
		voicemailAction = $bindable<'hangup' | 'leave_message' | 'continue'>('hangup'),
		voicemailMessage = $bindable(''),
		recordingEnabled = $bindable(true),
		recordingConsentMessage = $bindable(''),
		transcriptEmails = $bindable<string[]>([]),
		forwardPhoneNumber = $bindable(''),
		selectedKnowledgeDocIds = $bindable<string[]>([]),
		selectedWebsiteSourceIds = $bindable<string[]>([]),
		selfImproveEnabled = $bindable(false),
		autoRetryEnabled = $bindable(false),
		autoRetryMaxAttempts = $bindable(3),
		autoRetryDelayMinutes = $bindable(60),
		// Integration allowlist: ``null`` = "no allowlist, every ACTIVE
		// workspace connection is fair game" (the safe default for new
		// assistants); ``string[]`` = explicit set of connection ids.
		selectedIntegrationConnectionIds = $bindable<string[] | null>(null),
		// Backend role key (e.g. ``appointment_agent``). Used to sort
		// recommended integration providers to the top and flag them with
		// a "Recommended" badge. Optional — omitting falls back to no
		// preference.
		selectedRoleKey = undefined,
		disabled = false,
		// Optional snippet rendered at the top of the "About" card, to the
		// left of the name + voice grid. The detail page fills it with
		// ``AvatarUpload`` (avatar + upload/delete buttons); the create page
		// fills it with a seeded preview ``Avatar`` (no upload UI).
		profileSlot = undefined,
		// Optional "hired on …" suffix appended to the card description with
		// a bullet separator. Detail page passes the formatted hire date;
		// create page omits it (assistant not yet persisted). Keeps the
		// employee-fiction detail without adding a second row to the page
		// header.
		hiredAtLabel = undefined
	}: {
		name: string;
		description: string;
		systemPrompt: string;
		llmModel: string;
		temperature: number;
		vadMode: string;
		silenceTimeoutSeconds: number;
		maxDurationSeconds: number;
		voice: string;
		sendFirstMessage: boolean;
		firstMessage: string;
		toolsJson: string;
		enabledBuiltinTools: string[];
		voicemailDetection: boolean;
		voicemailAction: 'hangup' | 'leave_message' | 'continue';
		voicemailMessage: string;
		recordingEnabled: boolean;
		recordingConsentMessage: string;
		transcriptEmails: string[];
		forwardPhoneNumber: string;
		selectedKnowledgeDocIds: string[];
		selectedWebsiteSourceIds: string[];
		selfImproveEnabled: boolean;
		autoRetryEnabled: boolean;
		autoRetryMaxAttempts: number;
		autoRetryDelayMinutes: number;
		selectedIntegrationConnectionIds: string[] | null;
		selectedRoleKey?: string;
		disabled?: boolean;
		profileSlot?: Snippet;
		hiredAtLabel?: string;
	} = $props();

	// Internal state
	let showAdvanced = $state(false);
	let toolsJsonError = $state('');
	let isLoadingKnowledge = $state(false);
	let availableKnowledgeDocs = $state<KnowledgeDocument[]>([]);
	let availableWebsiteSources = $state<WebsiteSource[]>([]);
	let isLoadingIntegrations = $state(false);
	let availableIntegrationConnections = $state<IntegrationConnection[]>([]);
	let availableIntegrationProviders = $state<IntegrationProviderInfo[]>([]);
	// "All ACTIVE workspace connections" vs "Custom subset". When the user
	// flips to custom we materialize the current set of ids; flipping back
	// to "all" restores the null sentinel.
	let useAllIntegrations = $derived(selectedIntegrationConnectionIds === null);

	// Providers recommended for the current role, in priority order. Empty
	// array (``custom`` / ``support``) means "no preference — show in the
	// original order with no badge".
	let recommendedProviders = $derived(
		ASSISTANT_ROLES.find((r) => r.backendKey === selectedRoleKey)?.recommendedProviders ?? []
	);
	let recommendedProviderSet = $derived(new Set(recommendedProviders));
	// Stable sort: recommended providers first (preserving their priority
	// order), then everything else in its original order.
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

	type KnowledgeItem =
		| { kind: 'doc'; id: string; name: string; data: KnowledgeDocument }
		| { kind: 'website'; id: string; name: string; data: WebsiteSource };

	let knowledgeItems = $derived<KnowledgeItem[]>(
		[
			...availableKnowledgeDocs.map((d) => ({ kind: 'doc' as const, id: d.id, name: d.original_filename, data: d })),
			...availableWebsiteSources.map((w) => ({ kind: 'website' as const, id: w.id, name: w.name, data: w }))
		].sort((a, b) => a.name.localeCompare(b.name))
	);

	// Validation error state
	let nameError = $state('');
	let firstMessageError = $state('');
	let recordingConsentError = $state('');

	const builtinToolOptions = [
		{
			id: 'transfer',
			get name() {
				return m.assistants_form_transfertool();
			},
			get description() {
				return m.assistants_form_transfertooldesc();
			}
		},
		{
			id: 'sms',
			get name() {
				return m.assistants_form_smstool();
			},
			get description() {
				return m.assistants_form_smstooldesc();
			}
		},
		{
			id: 'dtmf',
			get name() {
				return m.assistants_form_dtmftool();
			},
			get description() {
				return m.assistants_form_dtmftooldesc();
			}
		}
	];

	export async function loadKnowledgeDocuments() {
		isLoadingKnowledge = true;
		try {
			const [docsResponse, websitesResponse] = await Promise.all([
				listDocuments({ query: { page: 1, page_size: 100, source_type: 'upload' }, throwOnError: true }),
				listSources({ query: { page: 1, page_size: 100 }, throwOnError: true })
			]);
			availableKnowledgeDocs = docsResponse.items;
			availableWebsiteSources = (websitesResponse.items ?? []).filter((w) => w.page_count > 0);
		} catch (err) {
			console.error('Failed to load knowledge documents:', err);
		} finally {
			isLoadingKnowledge = false;
		}
	}

	export async function loadIntegrations() {
		isLoadingIntegrations = true;
		try {
			const [connectionsResponse, providersResponse] = await Promise.all([
				listConnections({ throwOnError: true }),
				listProviders({ throwOnError: true })
			]);
			availableIntegrationConnections = connectionsResponse.items;
			availableIntegrationProviders = providersResponse.items;
		} catch (err) {
			console.error('Failed to load integrations:', err);
		} finally {
			isLoadingIntegrations = false;
		}
	}

	function providerLabel(providerKey: string): string {
		const provider = availableIntegrationProviders.find((p) => p.provider === providerKey);
		return provider ? translateKey(provider.name_i18n_key) : providerKey;
	}

	function toggleAllIntegrations(checked: boolean) {
		if (checked) {
			selectedIntegrationConnectionIds = null;
		} else {
			// Materialize current effective set: all currently active
			// connections become the explicit allowlist so the user can
			// then pick which to remove.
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

	function handleValidateToolsJson() {
		const result = validateToolsJson(toolsJson, {
			mustBeArray: m.assistants_form_toolsjsonmustbearray(),
			invalid: m.assistants_form_toolsjsoninvalid()
		});
		toolsJsonError = result.error;
	}

	export function isToolsJsonValid(): boolean {
		const result = validateToolsJson(toolsJson, {
			mustBeArray: m.assistants_form_toolsjsonmustbearray(),
			invalid: m.assistants_form_toolsjsoninvalid()
		});
		toolsJsonError = result.error;
		return result.valid;
	}

	export async function validate(): Promise<boolean> {
		nameError = name.trim() ? '' : m.assistants_form_namerequired();
		firstMessageError = sendFirstMessage && !firstMessage.trim() ? m.assistants_form_firstmessagerequired() : '';
		recordingConsentError =
			recordingEnabled && !recordingConsentMessage.trim() ? m.assistants_form_consentmessagerequired() : '';

		// Reuse existing tools validation
		handleValidateToolsJson();

		const hasError = !!(nameError || firstMessageError || recordingConsentError || toolsJsonError);
		if (hasError) {
			await tick();
			const el = document.querySelector('[aria-invalid="true"]') as HTMLElement;
			el?.scrollIntoView({ behavior: 'smooth', block: 'center' });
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
				{m.assistants_form_basicinfodesc()}{#if hiredAtLabel}
					<span class="opacity-60" aria-hidden="true"> · </span>{hiredAtLabel}{/if}
			</CardDescription>
		</div>
	</CardHeader>
	<CardContent class="space-y-4">
		<div class="grid gap-4 md:grid-cols-2">
			<div class="space-y-2">
				<Label for="name">{m.assistants_form_name()} *</Label>
				<Input
					id="name"
					placeholder={m.assistants_form_nameplaceholder()}
					bind:value={name}
					required
					{disabled}
					class={nameError ? 'border-destructive' : ''}
					aria-invalid={nameError ? 'true' : undefined}
					aria-describedby={nameError ? 'assistant-name-error' : undefined}
					oninput={() => (nameError = '')}
				/>
				{#if nameError}
					<p id="assistant-name-error" class="text-destructive text-xs">{nameError}</p>
				{/if}
			</div>
			<div class="space-y-2">
				<Label for="voice">{m.assistants_form_voice()}</Label>
				<Select
					id="voice"
					bind:value={voice}
					options={VOICES.map((v) => ({ value: v, label: v.charAt(0).toUpperCase() + v.slice(1) }))}
					{disabled}
				/>
			</div>
		</div>
		<div class="space-y-2">
			<Label for="description">{m.assistants_form_description()}</Label>
			<Input
				id="description"
				placeholder={m.assistants_form_descriptionplaceholder()}
				bind:value={description}
				{disabled}
			/>
		</div>
		<div class="space-y-2">
			<Label for="temperature">{m.assistants_form_temperature()}</Label>
			<Slider id="temperature" min={0} max={1} step={0.1} bind:value={temperature} {disabled} />
			<div class="text-muted-foreground flex justify-between text-xs">
				<span class={temperature <= 0.3 ? 'text-primary' : ''}>{m.assistants_form_temperatureprecise()}</span>
				<span class={temperature > 0.3 && temperature < 0.7 ? 'text-primary' : ''}
					>{m.assistants_form_temperaturebalanced()}</span
				>
				<span class={temperature >= 0.7 ? 'text-primary' : ''}>{m.assistants_form_temperaturecreative()}</span>
			</div>
		</div>
	</CardContent>
</Card>

<!-- System Prompt -->
<Card>
	<CardHeader>
		<CardTitle>{m.assistants_form_systemprompt()}</CardTitle>
		<CardDescription>{m.assistants_form_systempromptdesc()}</CardDescription>
	</CardHeader>
	<CardContent>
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
			<div class="space-y-2">
				<Label for="firstMessage">{m.assistants_form_message()} *</Label>
				<Input
					id="firstMessage"
					placeholder={m.assistants_form_firstmessageplaceholder()}
					bind:value={firstMessage}
					required
					{disabled}
					class={firstMessageError ? 'border-destructive' : ''}
					aria-invalid={firstMessageError ? 'true' : undefined}
					aria-describedby={firstMessageError ? 'firstMessage-error' : undefined}
					oninput={() => (firstMessageError = '')}
				/>
				{#if firstMessageError}
					<p id="firstMessage-error" class="text-destructive text-xs">{firstMessageError}</p>
				{/if}
			</div>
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
				<div class="space-y-2">
					<Label for="recordingConsentMessage">{m.assistants_form_recordingconsentmessage()} *</Label>
					<Input
						id="recordingConsentMessage"
						placeholder={m.assistants_form_recordingconsentmessageplaceholder()}
						bind:value={recordingConsentMessage}
						required
						{disabled}
						class={recordingConsentError ? 'border-destructive' : ''}
						aria-invalid={recordingConsentError ? 'true' : undefined}
						aria-describedby={recordingConsentError ? 'recordingConsentMessage-error' : undefined}
						oninput={() => (recordingConsentError = '')}
					/>
					{#if recordingConsentError}
						<p id="recordingConsentMessage-error" class="text-destructive text-xs">{recordingConsentError}</p>
					{/if}
				</div>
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
				{#if availableKnowledgeDocs.length === 0 && availableWebsiteSources.length === 0}
					<div class="text-muted-foreground bg-muted/30 rounded-xl p-3 text-center text-sm">
						{m.assistants_knowledge_nosources()}
					</div>
				{:else}
					<div class="bg-muted/30 max-h-64 space-y-1 overflow-y-auto rounded-xl p-2">
						{#each knowledgeItems as item (item.id)}
							<label
								class="hover:bg-muted/50 flex cursor-pointer items-center justify-between gap-3 rounded-md px-2 py-1.5 transition-colors"
							>
								<div class="flex min-w-0 flex-1 items-center gap-2">
									{#if item.kind === 'doc'}
										<FileText class="text-info h-4 w-4 shrink-0" />
									{:else}
										<Globe class="text-success h-4 w-4 shrink-0" />
									{/if}
									<span class="truncate text-sm">{item.name}</span>
								</div>
								<Switch
									checked={item.kind === 'doc'
										? selectedKnowledgeDocIds.includes(item.id)
										: selectedWebsiteSourceIds.includes(item.id)}
									onchange={() => {
										if (item.kind === 'doc') {
											if (selectedKnowledgeDocIds.includes(item.id)) {
												selectedKnowledgeDocIds = selectedKnowledgeDocIds.filter((id) => id !== item.id);
											} else {
												selectedKnowledgeDocIds = [...selectedKnowledgeDocIds, item.id];
											}
										} else {
											if (selectedWebsiteSourceIds.includes(item.id)) {
												selectedWebsiteSourceIds = selectedWebsiteSourceIds.filter((id) => id !== item.id);
											} else {
												selectedWebsiteSourceIds = [...selectedWebsiteSourceIds, item.id];
											}
										}
									}}
									{disabled}
									aria-label={item.name}
								/>
							</label>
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
						{disabled}
						aria-label={m.assistants_form_integrationsuseall()}
					/>
					<Label for="useAllIntegrations" class="cursor-pointer">
						{m.assistants_form_integrationsuseall()}
					</Label>
				</div>

				{#if availableIntegrationConnections.length === 0}
					<div class="text-muted-foreground bg-muted/30 rounded-xl p-3 text-center text-sm">
						{m.assistants_form_integrationsnone()}
					</div>
				{:else if !useAllIntegrations}
					<div class="bg-muted/30 max-h-64 space-y-1 overflow-y-auto rounded-xl p-2">
						{#each sortedIntegrationConnections as connection (connection.id)}
							<label
								class="hover:bg-muted/50 flex cursor-pointer items-center justify-between gap-3 rounded-md px-2 py-1.5 transition-colors"
							>
								<div class="flex min-w-0 flex-1 items-center gap-2">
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
								</div>
								<Switch
									checked={(selectedIntegrationConnectionIds ?? []).includes(connection.id)}
									onchange={() => toggleIntegrationConnection(connection.id)}
									disabled={disabled || connection.status !== 'active'}
									aria-label={connection.display_name}
								/>
							</label>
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
					class="text-muted-foreground ml-4 h-5 w-5 shrink-0 transition-transform duration-200 {showAdvanced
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

	<!-- Call Behavior -->
	<Card>
		<CardHeader>
			<CardTitle>{m.assistants_form_callbehavior()}</CardTitle>
			<CardDescription>{m.assistants_form_callbehaviordesc()}</CardDescription>
		</CardHeader>
		<CardContent>
			<div class="grid gap-4 md:grid-cols-3">
				<div class="space-y-2">
					<Label for="vadMode">{m.assistants_form_vadmode()}</Label>
					<Slider
						id="vadMode"
						min={0}
						max={2}
						step={1}
						value={vadMode === 'high' ? 2 : vadMode === 'medium' ? 1 : 0}
						onchange={(v) => {
							vadMode = v === 2 ? 'high' : v === 1 ? 'medium' : 'low';
						}}
						{disabled}
					/>
					<div class="text-muted-foreground flex justify-between text-xs">
						<span class={vadMode === 'low' ? 'text-primary' : ''}>{m.assistants_form_vadmode_low()}</span>
						<span class={vadMode === 'medium' ? 'text-primary' : ''}>{m.assistants_form_vadmode_medium()}</span>
						<span class={vadMode === 'high' ? 'text-primary' : ''}>{m.assistants_form_vadmode_high()}</span>
					</div>
				</div>
				<div class="space-y-2">
					<Label for="silenceTimeout"
						>{m.assistants_form_silencetimeout()}: {formatDurationLong(silenceTimeoutSeconds)}</Label
					>
					<Slider id="silenceTimeout" min={5} max={120} step={5} bind:value={silenceTimeoutSeconds} {disabled} />
					<p class="text-muted-foreground text-xs">{m.assistants_form_silencetimeoutdesc()}</p>
				</div>
				<div class="space-y-2">
					<Label for="maxDuration">{m.assistants_form_maxduration()}: {formatDurationLong(maxDurationSeconds)}</Label>
					<Slider id="maxDuration" min={60} max={1800} step={60} bind:value={maxDurationSeconds} {disabled} />
					<p class="text-muted-foreground text-xs">{m.assistants_form_maxdurationdesc()}</p>
				</div>
			</div>
		</CardContent>
	</Card>

	<!-- Tools -->
	<Card>
		<CardHeader>
			<CardTitle>{m.assistants_form_tools()}</CardTitle>
			<CardDescription>{m.assistants_form_toolsdesc()}</CardDescription>
		</CardHeader>
		<CardContent class="space-y-6">
			<div class="space-y-3">
				<div class="grid gap-3 sm:grid-cols-3">
					{#each builtinToolOptions as tool (tool.id)}
						<button
							type="button"
							onclick={() => handleToggleBuiltinTool(tool.id)}
							{disabled}
							class="border-input hover:bg-secondary card-interactive flex items-center gap-3 rounded-xl border p-3 text-left {enabledBuiltinTools.includes(
								tool.id
							)
								? 'border-primary bg-primary/5'
								: ''}"
						>
							<div
								class="flex h-5 w-5 items-center justify-center rounded border {enabledBuiltinTools.includes(tool.id)
									? 'border-primary bg-primary text-primary-foreground'
									: 'border-input'}"
							>
								{#if enabledBuiltinTools.includes(tool.id)}
									<Check class="h-3 w-3" strokeWidth={3} />
								{/if}
							</div>
							<div>
								<div class="text-sm font-medium">{tool.name}</div>
								<div class="text-muted-foreground text-xs">{tool.description}</div>
							</div>
						</button>
					{/each}
				</div>
			</div>
			{#if enabledBuiltinTools.includes('transfer')}
				<div class="space-y-2">
					<Label for="forwardPhoneNumber">{m.assistants_form_forwardnumber()}</Label>
					<Input
						id="forwardPhoneNumber"
						type="tel"
						placeholder={m.calls_form_phonenumberplaceholder()}
						bind:value={forwardPhoneNumber}
						{disabled}
					/>
					<p class="text-muted-foreground text-xs">{m.assistants_form_forwardnumberhelp()}</p>
				</div>
			{/if}
			<div class="space-y-2">
				<div class="flex items-center justify-between">
					<Label for="toolsJson">{m.assistants_form_customtools()}</Label>
					<button
						type="button"
						class="text-muted-foreground hover:text-primary text-xs"
						disabled={!toolsJson.trim()}
						onclick={() => {
							try {
								const parsed = JSON.parse(toolsJson);
								toolsJson = JSON.stringify(parsed, null, 2);
								toolsJsonError = '';
							} catch {
								toolsJsonError = m.assistants_form_toolsjsoninvalid();
							}
						}}
					>
						{m.assistants_form_formatjson()}
					</button>
				</div>
				<div class="relative">
					<Textarea
						id="toolsJson"
						bind:value={toolsJson}
						oninput={() => handleValidateToolsJson()}
						{disabled}
						placeholder={toolsJsonExample}
						class="min-h-[150px] font-mono text-sm {toolsJsonError ? 'border-destructive focus:ring-destructive' : ''}"
						aria-invalid={toolsJsonError ? 'true' : undefined}
						aria-describedby={toolsJsonError ? 'toolsJson-error' : undefined}
					/>
					{#if !toolsJsonError && toolsJson.trim()}
						<div class="absolute top-2 right-2">
							<Check class="text-success h-4 w-4" />
						</div>
					{/if}
				</div>
				{#if toolsJsonError}
					<p id="toolsJson-error" class="text-destructive text-xs">{toolsJsonError}</p>
				{:else}
					<p class="text-muted-foreground text-xs">{m.assistants_form_customtoolshelp()}</p>
				{/if}
			</div>
		</CardContent>
	</Card>

	<!-- Voicemail Detection -->
	<Card>
		<CardHeader>
			<CardTitle>{m.assistants_form_voicemaildetection()}</CardTitle>
			<CardDescription>{m.assistants_form_voicemaildetectiondesc()}</CardDescription>
		</CardHeader>
		<CardContent>
			<div class="space-y-4">
				<div class="flex items-center gap-3">
					<Switch
						id="voicemailDetection"
						bind:checked={voicemailDetection}
						{disabled}
						aria-label={m.assistants_form_enablevoicemaildetection()}
					/>
					<Label for="voicemailDetection" class="cursor-pointer">
						{m.assistants_form_enablevoicemaildetection()}
					</Label>
				</div>

				{#if voicemailDetection}
					<div class="space-y-4">
						<div class="space-y-2">
							<Label for="voicemailAction">{m.assistants_form_voicemailaction()}</Label>
							<Select
								id="voicemailAction"
								bind:value={voicemailAction}
								options={[
									{ value: 'hangup', label: m.assistants_form_voicemailhangup() },
									{ value: 'leave_message', label: m.assistants_form_voicemailleavemessage() },
									{ value: 'continue', label: m.assistants_form_voicemailcontinue() }
								]}
								{disabled}
							/>
						</div>

						{#if voicemailAction === 'leave_message'}
							<div class="space-y-2">
								<Label for="voicemailMessage">{m.assistants_form_voicemailmessage()}</Label>
								<Textarea
									id="voicemailMessage"
									placeholder={m.assistants_form_voicemailmessageplaceholder()}
									bind:value={voicemailMessage}
									{disabled}
									rows={3}
								/>
							</div>
						{/if}
					</div>
				{/if}
			</div>
		</CardContent>
	</Card>

	<!-- Auto-retry on no answer -->
	<Card>
		<CardHeader>
			<CardTitle>{m.assistants_form_autoretry()}</CardTitle>
			<CardDescription>{m.assistants_form_autoretrydesc()}</CardDescription>
		</CardHeader>
		<CardContent>
			<div class="space-y-4">
				<div class="flex items-center gap-3">
					<Switch
						id="autoRetryEnabled"
						bind:checked={autoRetryEnabled}
						{disabled}
						aria-label={m.assistants_form_enableautoretry()}
					/>
					<Label for="autoRetryEnabled" class="cursor-pointer">
						{m.assistants_form_enableautoretry()}
					</Label>
				</div>

				{#if autoRetryEnabled}
					<div class="grid gap-4 md:grid-cols-2">
						<div class="space-y-2">
							<Label for="autoRetryMaxAttempts">{m.assistants_form_retrymaxattempts()}</Label>
							<Input
								id="autoRetryMaxAttempts"
								type="number"
								min={1}
								max={10}
								bind:value={autoRetryMaxAttempts}
								{disabled}
							/>
						</div>
						<div class="space-y-2">
							<Label for="autoRetryDelayMinutes">{m.assistants_form_retrydelayminutes()}</Label>
							<Input
								id="autoRetryDelayMinutes"
								type="number"
								min={1}
								max={1440}
								bind:value={autoRetryDelayMinutes}
								{disabled}
							/>
						</div>
					</div>
				{/if}
			</div>
		</CardContent>
	</Card>
{/if}
