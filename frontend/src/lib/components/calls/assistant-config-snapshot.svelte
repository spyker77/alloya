<script lang="ts">
	import type { AssistantConfig } from '$lib/api/generated';
	import * as m from '$lib/i18n/messages-dashboard';
	import { voiceLabel, ampluaLabel } from '$lib/i18n/lookups-dashboard';
	let { config }: { config: AssistantConfig } = $props();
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
			<dt class="text-muted-foreground">{m.assistants_form_firstmessage()}</dt>
			<dd>
				{config.first_message_mode === 'assistant-speaks-first'
					? m.calls_snapshot_assistant_first()
					: m.calls_snapshot_caller_first()}
			</dd>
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
	<p class="text-muted-foreground text-xs">{m.calls_snapshot_access_boundary()}</p>
	<section class="space-y-2">
		<h3 class="font-medium">{m.assistants_form_systemprompt()}</h3>
		<p class="bg-muted rounded-lg p-3 whitespace-pre-wrap">{config.raw_system_prompt || '—'}</p>
	</section>
	{#if config.first_message_mode === 'assistant-speaks-first' && config.first_message}
		<section class="space-y-2">
			<h3 class="font-medium">{m.assistants_form_firstmessage()}</h3>
			<p class="whitespace-pre-wrap">{config.first_message}</p>
		</section>
	{/if}
	{#if config.recording_enabled && config.recording_consent_message}
		<section class="space-y-2">
			<h3 class="font-medium">{m.assistants_form_recordingconsentmessage()}</h3>
			<p class="whitespace-pre-wrap">{config.recording_consent_message}</p>
		</section>
	{/if}
	<details>
		<summary
			class="focus-visible:ring-ring flex cursor-pointer items-center rounded-md focus-visible:ring-2 focus-visible:outline-none pointer-coarse:min-h-11"
			>{m.calls_snapshot_full_instructions()}</summary
		>
		<p class="bg-muted mt-2 rounded-lg p-3 whitespace-pre-wrap">{config.system_prompt}</p>
	</details>
</div>
