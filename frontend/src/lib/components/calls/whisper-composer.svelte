<script lang="ts">
	import { SendHorizontal } from '@lucide/svelte';
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { sendWhisper } from '$lib/api/generated';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Spinner } from '$lib/components/ui/spinner';
	import { createResource } from '$lib/utils/resource.svelte';
	import { getErrorMessage } from '$lib/utils';

	let { callId }: { callId: string | null } = $props();

	let whisperText = $state('');
	let pendingWhisperText = $state('');

	const WHISPER_PRESETS = [
		{
			key: 'wrapUp',
			label: () => m.whisper_presets_wrapup(),
			instruction: () => m.whisper_presets_wrapupinstruction()
		},
		{
			key: 'slowDown',
			label: () => m.whisper_presets_slowdown(),
			instruction: () => m.whisper_presets_slowdowninstruction()
		},
		{
			key: 'askRepeat',
			label: () => m.whisper_presets_askrepeat(),
			instruction: () => m.whisper_presets_askrepeatinstruction()
		},
		{
			key: 'concise',
			label: () => m.whisper_presets_concise(),
			instruction: () => m.whisper_presets_conciseinstruction()
		},
		{
			key: 'transfer',
			label: () => m.whisper_presets_transfer(),
			instruction: () => m.whisper_presets_transferinstruction()
		}
	];

	const whisperAction = createResource(
		async () => {
			if (!callId || !pendingWhisperText.trim()) return;
			await sendWhisper({
				path: { call_id: callId },
				body: { text: pendingWhisperText.trim() },
				throwOnError: true
			});
			whisperText = '';
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtosendwhisper()), toast: true }
	);

	function handleSendWhisper(text: string) {
		if (!text.trim() || whisperAction.isLoading) return;
		pendingWhisperText = text;
		void whisperAction.run();
	}
</script>

<div class="border-border mt-4 space-y-2 border-t pt-3">
	<div class="flex scrollbar-thin gap-1.5 overflow-x-auto pb-1">
		{#each WHISPER_PRESETS as preset (preset.key)}
			<button
				type="button"
				class="border-border text-muted-foreground hover:bg-muted hover:text-foreground shrink-0 cursor-pointer rounded-full border px-2.5 py-0.5 text-xs transition-colors disabled:opacity-50"
				disabled={whisperAction.isLoading}
				onclick={() => handleSendWhisper(preset.instruction())}
			>
				{preset.label()}
			</button>
		{/each}
	</div>
	<div class="flex gap-2">
		<Input
			bind:value={whisperText}
			placeholder={m.whisper_placeholder()}
			disabled={whisperAction.isLoading}
			class="flex-1"
			aria-label={m.whisper_inputlabel()}
			onkeydown={(e: KeyboardEvent) => {
				if (e.key === 'Enter' && !e.shiftKey) {
					e.preventDefault();
					handleSendWhisper(whisperText);
				}
			}}
		/>
		<Button
			size="icon"
			variant="outline"
			disabled={!whisperText.trim() || whisperAction.isLoading}
			onclick={() => handleSendWhisper(whisperText)}
			aria-label={m.whisper_send()}
		>
			{#if whisperAction.isLoading}
				<Spinner size="sm" />
			{:else}
				<SendHorizontal class="h-4 w-4" />
			{/if}
		</Button>
	</div>
</div>
