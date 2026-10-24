<script lang="ts">
	import type { AssistantConfigSnapshot } from '#lib/api/generated/index.js';
	import { MarkdownContent } from '#lib/components/ui/markdown-content/index.js';
	import { DisclosureButton } from '#lib/components/ui/disclosure-button/index.js';
	import * as m from '#lib/i18n/messages-dashboard.js';
	import { voiceLabel, ampluaLabel } from '#lib/i18n/lookups-dashboard.js';
	let { config }: { config: AssistantConfigSnapshot } = $props();
	const settingsId = $props.id();
	let settingsOpen = $state(false);
	function access(ids: string[] | null | undefined): string {
		return ids === null || ids === undefined
			? m.calls_snapshot_access_all()
			: ids.length === 0
				? m.calls_snapshot_access_none()
				: m.calls_snapshot_access_selected({ count: ids.length });
	}
</script>

<div class="space-y-5 text-sm wrap-anywhere">
	{#if config.specialty || config.description}<p>{config.specialty || config.description}</p>{/if}
	<section class="space-y-2">
		<h3 class="font-medium">{m.assistants_form_systemprompt()}</h3>
		<MarkdownContent value={config.raw_system_prompt || '—'} />
	</section>
	<DisclosureButton
		label={m.calls_snapshot_settings()}
		expanded={settingsOpen}
		controls={settingsId}
		onclick={() => (settingsOpen = !settingsOpen)}
	/>
	<div id={settingsId} hidden={!settingsOpen} class="space-y-5">
		<dl class="grid grid-cols-1 gap-3 sm:grid-cols-2">
			<div>
				<dt class="text-muted-foreground">{m.assistants_form_voice()}</dt>
				<dd>
					{voiceLabel(config.voice)}{#if config.amplua}
						· {ampluaLabel(config.amplua)}{/if}
				</dd>
			</div>
			<div>
				<dt class="text-muted-foreground">{m.assistants_form_recording()}</dt>
				<dd>{config.recording_enabled ? m.calls_snapshot_enabled() : m.calls_snapshot_disabled()}</dd>
			</div>
			<div>
				<dt class="text-muted-foreground">{m.integrations_title()}</dt>
				<dd>{access(config.enabled_integration_connection_ids)}</dd>
			</div>
			<div>
				<dt class="text-muted-foreground">{m.calls_snapshot_mcp()}</dt>
				<dd>{access(config.enabled_mcp_connection_ids)}</dd>
			</div>
		</dl>
		<section class="space-y-2">
			<h3 class="font-medium">{m.assistants_form_firstmessage()}</h3>
			<p class="text-muted-foreground">
				{config.first_message_mode === 'assistant-speaks-first'
					? m.calls_snapshot_assistant_first()
					: m.calls_snapshot_caller_first()}
			</p>
			{#if config.first_message_mode === 'assistant-speaks-first' && config.first_message}
				<p class="whitespace-pre-wrap">{config.first_message}</p>
			{/if}
		</section>
		{#if config.recording_enabled && config.recording_consent_message}
			<section class="space-y-2">
				<h3 class="font-medium">{m.assistants_form_recordingconsentmessage()}</h3>
				<p class="whitespace-pre-wrap">{config.recording_consent_message}</p>
			</section>
		{/if}
	</div>
</div>
