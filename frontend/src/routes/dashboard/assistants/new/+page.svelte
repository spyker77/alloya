<script lang="ts">
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import DashboardPageMeta from '#lib/components/DashboardPageMeta.svelte';
	import { dashboardRoleMessages } from '#lib/i18n/lookups-dashboard.js';
	import { goto } from '$app/navigation';
	import { onDestroy, onMount, tick } from 'svelte';
	import { createAssistant, uploadAvatar } from '#lib/api/generated/index.js';
	import { reachGoal, MetrikaGoal } from '#lib/utils/metrika.js';
	import type {
		AssistantCreate,
		RoleDefinitionResponse as RoleDefinition,
		BuiltinToolEnum
	} from '#lib/api/generated/index.js';

	import { toast } from 'svelte-sonner';
	import { Check } from '@lucide/svelte';
	import { getRoleByBackendKey } from '#lib/data/assistant-roles.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import { AvatarStageField } from '#lib/components/ui/avatar/index.js';
	import PageHeader from '#lib/components/ui/page-header/page-header.svelte';
	import { AssistantForm } from '#lib/components/assistant-form/index.js';
	import { AgentRole, DEFAULT_VOICE, FirstMessageMode, coerceVoice } from '#lib/constants.js';
	import {
		DEFAULT_AMPLUA,
		defaultAmpluaForVoice,
		isAmpluaCompatible,
		type YandexAmpluaType
	} from '#lib/data/voice-amplua.js';
	import { getErrorMessage } from '#lib/utils/index.js';
	import { trackUnsaved } from '#lib/stores/unsaved-changes.svelte.js';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { registerAssistantDraftTools, type AssistantDraft } from '#lib/components/assistant-form/webmcp.js';
	import { auth } from '#lib/stores/auth.svelte.js';
	import { WorkspaceRoleEnum } from '#lib/api/generated/index.js';

	let { data } = $props();

	let name = $state('');
	let description = $state('');
	let systemPrompt = $state('');
	let voice = $state(DEFAULT_VOICE);
	let amplua = $state<YandexAmpluaType>(DEFAULT_AMPLUA);
	let sendFirstMessage = $state(true);
	let firstMessage = $state('');
	let enabledBuiltinTools = $state<BuiltinToolEnum[]>([]);
	let recordingEnabled = $state(true);
	let recordingConsentMessage = $state(m.assistants_form_recordingconsentmessageplaceholder());
	let transcriptEmails = $state<string[]>([]);
	let transcriptEmailDraft = $state('');
	let forwardPhoneNumber = $state('');
	let selfImproveEnabled = $state(false);
	let selectedRole = $state<AgentRole>('custom');
	let selectedKnowledgeDocIds = $state<string[]>([]);
	let selectedIntegrationConnectionIds = $state<string[] | null>(null);
	let selectedMcpConnectionIds = $state<string[] | null>(null);

	let roles = $derived(data.roles);

	let assistantFormRef: AssistantForm;
	let appliedRole: RoleDefinition | null = null;
	let draftReady = $state(false);
	let disposed = false;

	function applyRoleContent(role: RoleDefinition) {
		appliedRole = role;
		selectedRole = role.role as AgentRole;
		systemPrompt = role.default_prompt;
		firstMessage = role.default_first_message || '';
		sendFirstMessage = role.default_first_message_mode === FirstMessageMode.ASSISTANT_SPEAKS_FIRST;
	}

	function applyRole(role: RoleDefinition) {
		if (createAction.isLoading || appliedRole?.role === role.role) return;
		applyRoleContent(role);

		voice = coerceVoice(role.default_voice);
		const proposedAmplua = (role.default_amplua as YandexAmpluaType | undefined) ?? defaultAmpluaForVoice(voice);
		amplua = isAmpluaCompatible(voice, proposedAmplua) ? proposedAmplua : defaultAmpluaForVoice(voice);

		enabledBuiltinTools = role.default_enabled_builtin_tools || [];
	}

	interface FormSnapshot {
		selectedRole: AgentRole;
		name: string;
		description: string;
		systemPrompt: string;
		voice: string;
		amplua: YandexAmpluaType;
		sendFirstMessage: boolean;
		firstMessage: string;
		enabledBuiltinTools: BuiltinToolEnum[];
		recordingEnabled: boolean;
		recordingConsentMessage: string;
		transcriptEmails: string[];
		transcriptEmailDraft: string;
		forwardPhoneNumber: string;
		selfImproveEnabled: boolean;
		stagedAvatar: string | null;
		selectedKnowledgeDocIds: string[];
		selectedIntegrationConnectionIds: string[] | null;
		selectedMcpConnectionIds: string[] | null;
	}

	function takeSnapshot(): FormSnapshot {
		return {
			selectedRole,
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
			stagedAvatar: stagedAvatar?.name ?? null,
			selectedKnowledgeDocIds: [...selectedKnowledgeDocIds],
			selectedIntegrationConnectionIds:
				selectedIntegrationConnectionIds === null ? null : [...selectedIntegrationConnectionIds],
			selectedMcpConnectionIds: selectedMcpConnectionIds === null ? null : [...selectedMcpConnectionIds]
		};
	}

	const unsavedTracker = trackUnsaved('assistant-new', takeSnapshot);

	onMount(() => {
		const defaultRole = roles.find((r) => r.role === AgentRole.CUSTOM);
		if (defaultRole) {
			applyRole(defaultRole);
		}
		unsavedTracker.capture();
		draftReady = true;
	});

	onDestroy(() => {
		disposed = true;
		draftReady = false;
		createAction.reset();
	});

	$effect(() => {
		if (!draftReady || !document.modelContext || window.top !== window || !canPrepareDraft()) return;
		return registerAssistantDraftTools(document.modelContext, {
			roles,
			available: canPrepareDraft,
			read: () => ({
				fingerprint: JSON.stringify(takeSnapshot()),
				draft: {
					role: selectedRole,
					name,
					description,
					system_prompt: systemPrompt,
					first_message: firstMessage,
					send_first_message: sendFirstMessage
				}
			}),
			apply: applyBrowserDraft,
			inspect: () => assistantFormRef.inspect()
		});
	});

	function canPrepareDraft() {
		return (
			draftReady &&
			auth.state.hasWorkspace &&
			auth.activeRole !== null &&
			auth.activeRole !== WorkspaceRoleEnum.VIEWER &&
			!createAction.isLoading
		);
	}

	async function applyBrowserDraft(patch: Partial<AssistantDraft>) {
		if (patch.role !== undefined && patch.role !== selectedRole) {
			const role = roles.find((role) => role.role === patch.role);
			if (!role) throw new Error('Role unavailable');
			applyRoleContent(role);
		}
		if (patch.name !== undefined) name = patch.name;
		if (patch.description !== undefined) description = patch.description;
		if (patch.system_prompt !== undefined) systemPrompt = patch.system_prompt;
		if (patch.first_message !== undefined) firstMessage = patch.first_message;
		if (patch.send_first_message !== undefined) sendFirstMessage = patch.send_first_message;
		await tick();
	}

	let stagedAvatar = $state<File | null>(null);

	const createAction = createResource(
		async (signal) => {
			const avatar = stagedAvatar;
			const payload: AssistantCreate = {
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
				role_type: selectedRole,
				knowledge_document_ids: selectedKnowledgeDocIds.length > 0 ? selectedKnowledgeDocIds : null,
				enabled_integration_connection_ids: selectedIntegrationConnectionIds,
				enabled_mcp_connection_ids: selectedMcpConnectionIds
			};

			const created = await createAssistant({ body: payload, signal, throwOnError: true });
			signal.throwIfAborted();

			if (avatar) {
				try {
					await uploadAvatar({
						path: { assistant_id: created.id },
						body: { file: avatar },
						signal,
						throwOnError: true
					});
				} catch {
					signal.throwIfAborted();
					toast.error(m.assistants_avatar_createuploadfailed());
				}
			}

			signal.throwIfAborted();
			reachGoal(MetrikaGoal.AssistantCreated);
			unsavedTracker.release();
			toast.success(m.toasts_assistantcreated());
			goto('/dashboard/assistants');
			return created;
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtocreate()), toast: true }
	);

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();
		if (!draftReady || createAction.isLoading) return;
		draftReady = false;
		const isValid = await assistantFormRef.validate();
		if (disposed) return;
		if (!isValid) {
			draftReady = true;
			return;
		}
		if (!(await createAction.run()) && !disposed) draftReady = true;
	}
</script>

<DashboardPageMeta title={m.assistants_new_title()} />

<div class="space-y-6">
	<PageHeader backHref="/dashboard/assistants" title={m.assistants_newassistant()} />

	<Card>
		<CardHeader>
			<CardTitle>{m.assistants_roles_title()}</CardTitle>
			<CardDescription>{m.assistants_roles_description()}</CardDescription>
		</CardHeader>
		<CardContent>
			<div class="grid gap-4 @xl:grid-cols-2 @4xl:grid-cols-3">
				{#each roles as role (role.role)}
					{@const RoleIcon = getRoleByBackendKey(role.role).icon}
					<button
						type="button"
						onclick={() => applyRole(role)}
						aria-pressed={selectedRole === role.role}
						disabled={!draftReady || createAction.isLoading}
						class="selection-surface group relative flex flex-col items-start rounded-lg p-4 text-left"
					>
						<div
							class="mb-3 flex h-10 w-10 items-center justify-center rounded-full {selectedRole === role.role
								? 'bg-primary text-primary-foreground'
								: 'bg-muted text-muted-foreground group-hover:bg-primary/10 group-hover:text-primary'}"
						>
							<RoleIcon class="h-5 w-5" />
						</div>
						<h4 class="font-medium">{dashboardRoleMessages(role.role)?.name()}</h4>
						<p class="text-muted-foreground mt-1 line-clamp-2 text-sm">
							{dashboardRoleMessages(role.role)?.description()}
						</p>
						<p class="text-muted-foreground/70 mt-2 text-xs">{dashboardRoleMessages(role.role)?.useCase()}</p>
						{#if selectedRole === role.role}
							<Check class="text-primary absolute top-3 right-3 h-4 w-4" aria-hidden="true" />
						{/if}
					</button>
				{/each}
			</div>
		</CardContent>
	</Card>

	<form onsubmit={handleSubmit} novalidate class="space-y-6">
		{#snippet profileSlot()}
			<AvatarStageField
				name={name || m.assistants_newassistant()}
				seed={name || 'alloya-new'}
				size="lg"
				bind:file={stagedAvatar}
				disabled={createAction.isLoading || createAction.data !== null}
			/>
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
			bind:transcriptEmailDraft
			bind:forwardPhoneNumber
			bind:selectedKnowledgeDocIds
			bind:selfImproveEnabled
			bind:selectedIntegrationConnectionIds
			bind:selectedMcpConnectionIds
			selectedRoleKey={selectedRole}
			disabled={createAction.isLoading || createAction.data !== null}
			{profileSlot}
		/>

		<ActionGroup layout="stack">
			<Button type="submit" disabled={!draftReady || createAction.isLoading}>
				{#if createAction.isLoading}
					<Spinner />
				{/if}
				{m.assistants_createassistant()}
			</Button>
			<Button variant="outline" href="/dashboard/assistants" disabled={!draftReady || createAction.isLoading}
				>{m.common_cancel()}</Button
			>
		</ActionGroup>
	</form>
</div>
