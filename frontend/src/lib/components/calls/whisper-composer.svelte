<script lang="ts">
	import { SendHorizontal } from '@lucide/svelte';
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { getCallWhisperAvailability, sendWhisper, type WhisperDeliveryStatusEnum } from '#lib/api/generated/index.js';
	import { SvelteMap } from 'svelte/reactivity';
	import { onDestroy } from 'svelte';
	import { auth } from '#lib/stores/auth.svelte.js';
	import { liveWebSocket } from '#lib/stores/websocket.svelte.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { getErrorMessage } from '#lib/utils/index.js';

	let { callId }: { callId: string | null } = $props();

	const drafts = new SvelteMap<string, string>();
	const statuses = new SvelteMap<string, string>();
	const requests = new Map<string, { text: string; request_id: string }>();
	const whisperText = $derived(callId ? (drafts.get(callId) ?? '') : '');
	const permitted = $derived(auth.activeRole === 'owner' || auth.activeRole === 'admin');
	let available = $state<boolean | null>(null);
	let pending: { callId: string; text: string; request_id: string; fromDraft: boolean } | null = null;
	const STATUS_COPY = {
		delivered: m.whisper_delivered,
		unavailable: m.whisper_unavailable,
		failed: m.whisper_failed,
		timeout: m.whisper_timeout
	} satisfies Record<WhisperDeliveryStatusEnum, () => string>;

	$effect(() => {
		const id = callId;
		available = null;
		if (!id || !permitted) return;
		let revision = 0;
		const controller = new AbortController();
		async function refresh() {
			const requested = ++revision;
			available = null;
			try {
				const response = await getCallWhisperAvailability({
					path: { call_id: id! },
					signal: controller.signal,
					throwOnError: true
				});
				if (revision === requested && !controller.signal.aborted) available = response.available;
			} catch {
				if (revision === requested && !controller.signal.aborted) available = false;
			}
		}
		const offAvailability = liveWebSocket.on('whisper_availability', (event) => {
			if (event.call_id === id) {
				revision++;
				available = event.available;
			}
		});
		const offReconnect = liveWebSocket.on('reconnected', () => void refresh());
		void refresh();
		return () => {
			controller.abort();
			offAvailability();
			offReconnect();
		};
	});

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
		async (signal) => {
			const submission = pending;
			if (!submission) return;
			const response = await sendWhisper({
				path: { call_id: submission.callId },
				body: { text: submission.text, request_id: submission.request_id },
				signal,
				throwOnError: true
			});
			if (signal.aborted) return;
			if (response.request_id !== submission.request_id) throw new Error(m.whisper_timeout());
			statuses.set(submission.callId, STATUS_COPY[response.status]());
			if (response.status !== 'delivered') {
				if (response.status === 'unavailable') {
					requests.delete(submission.callId);
					if (callId === submission.callId) available = false;
				}
				throw new Error(STATUS_COPY[response.status]());
			}
			requests.delete(submission.callId);
			if (submission.fromDraft && drafts.get(submission.callId)?.trim() === submission.text)
				drafts.delete(submission.callId);
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtosendwhisper()), toast: true }
	);
	onDestroy(() => whisperAction.reset());

	async function handleSendWhisper(text: string, fromDraft: boolean) {
		text = text.trim();
		if (!callId || !permitted || available !== true || !text || text.length > 500 || whisperAction.isLoading) return;
		const id = callId;
		const previous = requests.get(id);
		const request = previous?.text === text ? previous : { text, request_id: crypto.randomUUID() };
		requests.set(id, request);
		pending = { callId: id, ...request, fromDraft };
		statuses.delete(id);
		await whisperAction.run();
		if (whisperAction.error) statuses.set(id, whisperAction.error);
	}
</script>

<div class="border-border mt-4 space-y-2 border-t pt-3">
	{#if !permitted}
		<p class="text-muted-foreground text-xs">{m.whisper_role_required()}</p>
	{:else}
		<div class="flex scrollbar-thin gap-1.5 overflow-x-auto pb-1">
			{#each WHISPER_PRESETS as preset (preset.key)}
				<button
					type="button"
					class="border-border text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:ring-ring shrink-0 cursor-pointer rounded-full border px-2.5 py-0.5 text-xs transition-colors focus-visible:ring-2 focus-visible:outline-none disabled:opacity-50 pointer-coarse:min-h-11"
					disabled={!callId || available !== true || whisperAction.isLoading}
					onclick={() => void handleSendWhisper(preset.instruction(), false)}
				>
					{preset.label()}
				</button>
			{/each}
		</div>
		<div class="flex gap-2">
			<Input
				value={whisperText}
				oninput={(event) => {
					if (callId) drafts.set(callId, event.currentTarget.value);
				}}
				maxlength={500}
				placeholder={m.whisper_placeholder()}
				disabled={!callId}
				class="min-w-0 flex-1"
				aria-label={m.whisper_inputlabel()}
				onkeydown={(e: KeyboardEvent) => {
					if (e.key === 'Enter' && !e.shiftKey) {
						e.preventDefault();
						void handleSendWhisper(whisperText, true);
					}
				}}
			/>
			<Button
				size="icon"
				variant="outline"
				disabled={!callId ||
					available !== true ||
					!whisperText.trim() ||
					whisperText.trim().length > 500 ||
					whisperAction.isLoading}
				onclick={() => void handleSendWhisper(whisperText, true)}
				aria-label={m.whisper_send()}
			>
				{#if whisperAction.isLoading}
					<Spinner size="sm" />
				{:else}
					<SendHorizontal class="h-4 w-4" />
				{/if}
			</Button>
		</div>
		<p class="text-muted-foreground text-xs wrap-anywhere" role="status">
			{whisperAction.isLoading
				? m.whisper_sending()
				: (callId && statuses.get(callId)) ||
					(available === null
						? m.whisper_checking()
						: available
							? m.whisper_delivery_boundary()
							: m.whisper_unavailable())}
		</p>
	{/if}
</div>
