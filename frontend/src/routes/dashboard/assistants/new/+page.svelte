<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';
	import { dashboardRoleMessages } from '$lib/i18n/lookups-dashboard';
	import { goto } from '$app/navigation';
	import { onMount } from 'svelte';
	import { createAssistant, linkAssistant } from '$lib/api/generated';
	import type {
		AssistantCreate,
		RoleDefinitionResponse as RoleDefinition,
		AgentRoleEnum as AgentRole,
		BuiltinToolEnum
	} from '$lib/api/generated';

	import { toast } from 'svelte-sonner';
	import {
		FlaskConical,
		TrendingUp,
		Smile,
		ClipboardList,
		Headphones,
		Settings,
		CalendarCheck,
		Bell,
		ShieldCheck,
		Circle,
		Check
	} from 'lucide-svelte';
	import { Button } from '$lib/components/ui/button';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Avatar } from '$lib/components/ui/avatar';
	import PageHeader from '$lib/components/ui/page-header/page-header.svelte';
	import { AssistantForm } from '$lib/components/assistant-form';
	import {
		FirstMessageMode,
		VoicemailAction,
		DEFAULT_VAD_MODE,
		DEFAULT_SILENCE_TIMEOUT_SECONDS,
		DEFAULT_MAX_DURATION_SECONDS,
		DEFAULT_VOICE,
		DEFAULT_MODEL,
		DEFAULT_LANGUAGE,
		coerceVoice,
		type VoicemailActionType
	} from '$lib/constants';
	import {
		DEFAULT_AMPLUA,
		defaultAmpluaForVoice,
		isAmpluaCompatible,
		type YandexAmpluaType
	} from '$lib/data/voice-amplua';
	import { getErrorMessage } from '$lib/utils';
	import { createResource } from '$lib/utils/resource.svelte';

	let { data } = $props();

	let name = $state('');
	let description = $state('');
	let systemPrompt = $state('');
	let llmModel = $state(DEFAULT_MODEL);
	let vadMode = $state(DEFAULT_VAD_MODE);
	let silenceTimeoutSeconds = $state(DEFAULT_SILENCE_TIMEOUT_SECONDS);
	let maxDurationSeconds = $state(DEFAULT_MAX_DURATION_SECONDS);
	let voice = $state(DEFAULT_VOICE);
	let amplua = $state<YandexAmpluaType>(DEFAULT_AMPLUA);
	let language = $state(DEFAULT_LANGUAGE);
	let sendFirstMessage = $state(true);
	let firstMessage = $state('');
	let toolsJson = $state('');
	let enabledBuiltinTools = $state<BuiltinToolEnum[]>([]);
	let voicemailDetection = $state(false);
	let voicemailAction = $state<VoicemailActionType>(VoicemailAction.HANGUP);
	let voicemailMessage = $state('');
	let recordingEnabled = $state(true);
	let recordingConsentMessage = $state(m.assistants_form_recordingconsentmessageplaceholder());
	let transcriptEmails = $state<string[]>([]);
	let forwardPhoneNumber = $state('');
	let selfImproveEnabled = $state(false);
	let autoRetryEnabled = $state(false);
	let autoRetryMaxAttempts = $state(3);
	let autoRetryDelayMinutes = $state(60);
	let selectedRole = $state<AgentRole>('custom');
	let selectedKnowledgeDocIds = $state<string[]>([]);
	let selectedWebsiteSourceIds = $state<string[]>([]);
	// New assistants default to "no allowlist" so they can use every active
	// workspace integration out of the box; users opt in to scoping later.
	let selectedIntegrationConnectionIds = $state<string[] | null>(null);

	// Role-based configuration — initialized from load function
	let roles = $derived(data.roles);

	let assistantFormRef: AssistantForm;

	function applyRole(role: RoleDefinition) {
		selectedRole = role.role as AgentRole;
		name = '';
		description = role.description;
		systemPrompt = role.default_prompt;
		firstMessage = role.default_first_message || '';
		sendFirstMessage = role.default_first_message_mode === FirstMessageMode.ASSISTANT_SPEAKS_FIRST;

		voice = coerceVoice(role.default_voice);
		const proposedAmplua = (role.default_amplua as YandexAmpluaType | undefined) ?? defaultAmpluaForVoice(voice);
		amplua = isAmpluaCompatible(voice, proposedAmplua) ? proposedAmplua : defaultAmpluaForVoice(voice);

		enabledBuiltinTools = role.default_enabled_builtin_tools || [];
		vadMode = role.default_vad_mode ?? DEFAULT_VAD_MODE;
		silenceTimeoutSeconds = role.default_silence_timeout_seconds ?? DEFAULT_SILENCE_TIMEOUT_SECONDS;
		maxDurationSeconds = role.default_max_duration_seconds ?? DEFAULT_MAX_DURATION_SECONDS;

		autoRetryEnabled = role.default_auto_retry_enabled ?? false;
		autoRetryMaxAttempts = role.default_max_retry_attempts ?? 3;
		autoRetryDelayMinutes = role.default_retry_delay_minutes ?? 60;

		voicemailDetection = role.default_voicemail_detection ?? false;
		voicemailAction = (role.default_voicemail_action as VoicemailActionType) || VoicemailAction.HANGUP;
	}

	onMount(async () => {
		const defaultRole = roles.find((r) => r.role === 'custom');
		if (defaultRole) {
			applyRole(defaultRole);
		}

		await assistantFormRef.loadKnowledgeDocuments();
		await assistantFormRef.loadIntegrations();
	});

	const createAction = createResource(
		async () => {
			const payload: AssistantCreate = {
				name,
				description: description || null,
				system_prompt: systemPrompt,
				llm_model: llmModel,
				vad_mode: vadMode,
				silence_timeout_seconds: silenceTimeoutSeconds,
				max_duration_seconds: maxDurationSeconds,
				voice,
				amplua,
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
				role_type: selectedRole,
				knowledge_document_ids: selectedKnowledgeDocIds.length > 0 ? selectedKnowledgeDocIds : null,
				enabled_integration_connection_ids: selectedIntegrationConnectionIds
			};

			const created = await createAssistant({ body: payload, throwOnError: true });

			// Link selected website sources to the new assistant.
			if (selectedWebsiteSourceIds.length > 0) {
				await Promise.all(
					selectedWebsiteSourceIds.map((sid) =>
						linkAssistant({
							path: { source_id: sid },
							body: { assistant_id: created.id },
							throwOnError: true
						})
					)
				);
			}

			toast.success(m.toasts_assistantcreated());
			goto('/dashboard/assistants');
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtocreate()) }
	);

	$effect(() => {
		if (createAction.error) toast.error(createAction.error);
	});

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();
		const isValid = await assistantFormRef.validate();
		if (!isValid) return;
		await createAction.run();
	}
</script>

<DashboardPageMeta title={m.assistants_new_title()} />

<div class="space-y-6">
	<PageHeader
		backHref="/dashboard/assistants"
		title={m.assistants_newassistant()}
		description={m.assistants_createassistantsubtitle()}
	/>

	<!-- Role Selection Section -->
	<Card>
		<CardHeader>
			<CardTitle>{m.assistants_roles_title()}</CardTitle>
			<CardDescription>{m.assistants_roles_description()}</CardDescription>
		</CardHeader>
		<CardContent>
			<div class="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
				{#each roles as role (role.role)}
					<button
						type="button"
						onclick={() => applyRole(role)}
						class="group card-interactive relative flex flex-col items-start rounded-lg border p-4 text-left {selectedRole ===
						role.role
							? 'border-primary bg-primary/5 ring-primary/20 ring-2'
							: 'border-input hover:border-primary/50'}"
					>
						<div
							class="mb-3 flex h-10 w-10 items-center justify-center rounded-lg {selectedRole === role.role
								? 'bg-primary text-primary-foreground'
								: 'bg-muted text-muted-foreground group-hover:bg-primary/10 group-hover:text-primary'}"
						>
							{#if role.icon === 'flask-conical' || role.icon === 'flask'}
								<FlaskConical class="h-5 w-5" />
							{:else if role.icon === 'trending-up'}
								<TrendingUp class="h-5 w-5" />
							{:else if role.icon === 'smile'}
								<Smile class="h-5 w-5" />
							{:else if role.icon === 'clipboard-list' || role.icon === 'clipboard'}
								<ClipboardList class="h-5 w-5" />
							{:else if role.icon === 'headphones' || role.icon === 'headset'}
								<Headphones class="h-5 w-5" />
							{:else if role.icon === 'settings'}
								<Settings class="h-5 w-5" />
							{:else if role.icon === 'calendar' || role.icon === 'calendar-check'}
								<CalendarCheck class="h-5 w-5" />
							{:else if role.icon === 'bell'}
								<Bell class="h-5 w-5" />
							{:else if role.icon === 'shield-check'}
								<ShieldCheck class="h-5 w-5" />
							{:else}
								<Circle class="h-5 w-5" />
							{/if}
						</div>
						<h4 class="font-medium">{dashboardRoleMessages(role.role)?.name()}</h4>
						<p class="text-muted-foreground mt-1 line-clamp-2 text-sm">
							{dashboardRoleMessages(role.role)?.description()}
						</p>
						<p class="text-muted-foreground/70 mt-2 text-xs">{dashboardRoleMessages(role.role)?.useCase()}</p>
						{#if selectedRole === role.role}
							<div class="bg-primary text-primary-foreground absolute top-2 right-2 rounded-full p-1">
								<Check class="h-3 w-3" strokeWidth={3} />
							</div>
						{/if}
					</button>
				{/each}
			</div>
		</CardContent>
	</Card>

	<form onsubmit={handleSubmit} novalidate class="space-y-6">
		<!--
			Preview avatar for the hire flow. The identicon is seeded by the
			in-progress name, so it mutates live as the operator types — the
			"identity materializes as you fill out the profile" moment. After
			save the detail page takes over with the same avatar (id-seeded)
			and the upload controls.
		-->
		{#snippet profileSlot()}
			<Avatar name={name || m.assistants_newassistant()} seed={name || 'alloya-new'} size="md" />
		{/snippet}

		<AssistantForm
			bind:this={assistantFormRef}
			bind:name
			bind:description
			bind:systemPrompt
			bind:llmModel
			bind:vadMode
			bind:silenceTimeoutSeconds
			bind:maxDurationSeconds
			bind:voice
			bind:amplua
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
			selectedRoleKey={selectedRole}
			disabled={createAction.isLoading}
			{profileSlot}
		/>

		<div class="flex gap-4">
			<Button type="submit" disabled={createAction.isLoading}>
				{#if createAction.isLoading}
					<Spinner />
				{/if}
				{m.assistants_createassistant()}
			</Button>
			<Button variant="outline" href="/dashboard/assistants" disabled={createAction.isLoading}
				>{m.common_cancel()}</Button
			>
		</div>
	</form>
</div>
