<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';
	import { callDirectionLabel } from '$lib/i18n/lookups-dashboard';
	import { onMount } from 'svelte';
	import { liveWebSocket } from '$lib/stores/websocket.svelte';
	import { liveCalls, type LiveCall } from '$lib/stores/live-calls.svelte';
	import { AudioListenStore } from '$lib/stores/audio-listen.svelte';
	import { toast } from 'svelte-sonner';
	import { sendWhisper } from '$lib/api/generated';
	import { createResource } from '$lib/utils/resource.svelte';
	import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '$lib/components/ui/card';
	import { PageHeader } from '$lib/components/ui/page-header';
	import { StatusBadge } from '$lib/components/ui/status-badge';
	import { Button } from '$lib/components/ui/button';
	import { Spinner } from '$lib/components/ui/spinner';
	import { MessageList } from '$lib/components/ui/message-list';
	import { ChatBubble } from '$lib/components/ui/chat-bubble';
	import { Input } from '$lib/components/ui/input';
	import { SectionEmpty } from '$lib/components/ui/empty-state';
	import { HandoverDivider } from '$lib/components/ui/handover-divider';
	import {
		getErrorMessage,
		formatDuration,
		formatCostMinor,
		isConversationMessage,
		isDisplayableMessage,
		buildTranscriptRows,
		speakerRole
	} from '$lib/utils';
	import { CallStatus, CallDirection } from '$lib/constants';
	import { Alert } from '$lib/components/ui/alert';
	import { ArrowRight, Phone, Send, Inbox, MessageSquare, Headphones, SendHorizontal } from 'lucide-svelte';

	let explicitCallId = $state<string | null>(null);
	let now = $state(Date.now());
	let audioListen = $state<AudioListenStore | null>(null);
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

	const wsState = $derived({
		status: liveWebSocket.status,
		error: liveWebSocket.error,
		reconnectAttempts: 0
	});

	const sortedCalls = $derived(liveCalls.sorted);
	const selectedCallId = $derived(
		explicitCallId && liveCalls.has(explicitCallId) ? explicitCallId : (sortedCalls[0]?.id ?? null)
	);
	const selectedCall = $derived(selectedCallId ? (liveCalls.get(selectedCallId) ?? null) : null);

	let displayMessages = $derived.by(() => {
		if (!selectedCall?.messages) return [];
		return selectedCall.messages.filter(isDisplayableMessage);
	});

	const messageRows = $derived(buildTranscriptRows(displayMessages));

	$effect(() => {
		const call = selectedCall;
		if (audioListen?.isListening) {
			if (!call || call.status !== CallStatus.PROCESSING) {
				audioListen.disconnect();
			}
		}
	});

	function getLastConversationMessage(messages: LiveCall['messages']): LiveCall['messages'][number] | undefined {
		for (let i = messages.length - 1; i >= 0; i--) {
			if (isConversationMessage(messages[i])) {
				return messages[i];
			}
		}
		return undefined;
	}

	function getElapsedDuration(call: LiveCall): string {
		if (call.status === CallStatus.PROCESSING) {
			const elapsed = Math.floor((now - call.startTime.getTime()) / 1000);
			return formatDuration(Math.max(0, elapsed));
		}
		return formatDuration(call.duration);
	}

	function toggleListen() {
		if (!audioListen) audioListen = new AudioListenStore();
		if (audioListen.isListening) {
			audioListen.disconnect();
		} else if (selectedCallId) {
			audioListen.connect(selectedCallId);
		}
	}

	const whisperAction = createResource(
		async () => {
			if (!selectedCallId || !pendingWhisperText.trim()) return;
			await sendWhisper({
				path: { call_id: selectedCallId },
				body: { text: pendingWhisperText.trim() },
				throwOnError: true
			});
			whisperText = '';
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtosendwhisper()) }
	);

	$effect(() => {
		if (whisperAction.error) toast.error(whisperAction.error);
	});

	function handleSendWhisper(text: string) {
		if (!text.trim() || whisperAction.isLoading) return;
		pendingWhisperText = text;
		void whisperAction.run();
	}

	onMount(() => {
		const offCallEnded = liveWebSocket.on('call_ended', (event) => {
			if (!liveCalls.has(event.call_id)) return;
			if (event.data.error) {
				toast.error(m.live_callendedwitherror({ error: event.data.error }), {
					id: `call-ended:${event.call_id}`
				});
			} else {
				toast.success(m.live_callcompleted({ duration: formatDuration(event.data.duration || 0) }), {
					id: `call-ended:${event.call_id}`
				});
			}
		});

		const timerInterval = setInterval(() => {
			now = Date.now();
		}, 1000);

		return () => {
			clearInterval(timerInterval);
			offCallEnded();
			audioListen?.disconnect();
		};
	});
</script>

<DashboardPageMeta title={m.live_title()} />

<div class="space-y-6">
	<PageHeader title={m.live_title()} description={m.live_subtitle()}>
		{#snippet actions()}
			<div class="flex items-center gap-2">
				{#if wsState.status === 'connecting'}
					<Spinner size="sm" />
					<span class="text-muted-foreground text-sm">{m.live_connecting()}</span>
				{:else if wsState.status === 'connected'}
					<span class="relative flex h-3 w-3">
						<span class="bg-success absolute inline-flex h-full w-full animate-ping rounded-full opacity-75"></span>
						<span class="bg-success relative inline-flex h-3 w-3 rounded-full"></span>
					</span>
					<span class="text-success-700 text-sm">{m.live_connected()}</span>
				{:else}
					<span class="relative flex h-3 w-3">
						<span class="bg-destructive relative inline-flex h-3 w-3 rounded-full"></span>
					</span>
					<span class="text-error-700 text-sm">{m.live_disconnected()}</span>
				{/if}
			</div>

			{#if wsState.status !== 'connected' && wsState.status !== 'connecting'}
				<Button variant="outline" size="sm" onclick={() => liveWebSocket.connect()}>
					{m.live_reconnect()}
				</Button>
			{/if}
		{/snippet}
	</PageHeader>

	{#if wsState.error}
		<Alert variant="error">{wsState.error}</Alert>
	{/if}

	<div class="grid gap-6 @4xl:grid-cols-3">
		<Card class="@4xl:col-span-1">
			<CardHeader>
				<CardTitle class="text-lg">{m.live_callslist()}</CardTitle>
				<CardDescription>{m.live_callslistdesc()}</CardDescription>
			</CardHeader>
			<CardContent class="p-0">
				{#if sortedCalls.length === 0}
					<div class="flex flex-col items-center justify-center py-12 text-center">
						<div class="bg-primary/15 mb-4 flex h-16 w-16 items-center justify-center rounded-2xl">
							<Phone class="text-primary h-8 w-8" strokeWidth={1.5} />
						</div>
						<p class="text-foreground font-medium">{m.live_noactivecalls()}</p>
						<p class="text-muted-foreground mt-1 text-sm">{m.live_waitingforcalls()}</p>
					</div>
				{:else}
					<div class="divide-border divide-y">
						{#each sortedCalls as call (call.id)}
							{@const lastMsg = getLastConversationMessage(call.messages)}
							<button
								class="hover:bg-muted/50 w-full cursor-pointer p-4 text-left transition-colors {selectedCallId ===
								call.id
									? 'bg-muted/50'
									: ''}"
								onclick={() => (explicitCallId = call.id)}
							>
								<div class="flex items-center gap-3">
									<div
										class="flex h-10 w-10 shrink-0 items-center justify-center rounded-full {call.direction ===
										CallDirection.OUTGOING
											? 'bg-success/10'
											: 'bg-info/10'}"
									>
										{#if call.direction === CallDirection.OUTGOING}
											<Send class="text-success-700 h-5 w-5" />
										{:else}
											<Inbox class="text-info-700 h-5 w-5" />
										{/if}
									</div>
									<div class="min-w-0 flex-1">
										<p class="truncate font-medium">{call.calledNumber}</p>
										<div class="mt-0.5 flex items-center gap-2">
											<span class="text-muted-foreground text-xs">{getElapsedDuration(call)}</span>
											{#if call.status === CallStatus.PROCESSING}
												<span class="relative flex h-2 w-2">
													<span
														class="bg-success absolute inline-flex h-full w-full animate-ping rounded-full opacity-75"
													></span>
													<span class="bg-success relative inline-flex h-2 w-2 rounded-full"></span>
												</span>
											{:else}
												<StatusBadge kind="call" status={call.status} class="px-1.5 py-0 text-[10px]" />
											{/if}
										</div>
									</div>
								</div>
								{#if lastMsg}
									<p class="text-muted-foreground mt-2 line-clamp-1 text-xs">
										{lastMsg.content}
									</p>
								{:else if call.messages.length > 0}
									<p class="text-muted-foreground mt-2 line-clamp-1 text-xs italic">
										{m.live_nomessages()}
									</p>
								{/if}
							</button>
						{/each}
					</div>
				{/if}
			</CardContent>
		</Card>

		<Card class="@4xl:col-span-2">
			<CardHeader>
				<div class="flex items-center justify-between">
					<div>
						<CardTitle class="text-lg">{m.live_transcriptiontitle()}</CardTitle>
						<CardDescription>
							{#if selectedCall}
								{selectedCall.calledNumber} • {callDirectionLabel(selectedCall.direction)}
							{:else}
								{m.live_selectcalltoview()}
							{/if}
						</CardDescription>
					</div>
					{#if selectedCall}
						<div class="flex items-center gap-2">
							{#if selectedCall.status === CallStatus.PROCESSING}
								<Button variant={audioListen?.isListening ? 'default' : 'ghost'} size="sm" onclick={toggleListen}>
									<Headphones class="h-4 w-4 {audioListen?.isListening ? 'animate-pulse' : ''}" />
									{audioListen?.isListening ? m.calls_details_stoplistening() : m.calls_details_listen()}
								</Button>
							{/if}
							<StatusBadge kind="call" status={selectedCall.status} />
							<a
								href="/dashboard/calls/{selectedCall.id}"
								class="text-muted-foreground hover:text-foreground transition-colors"
								title={m.live_viewdetails()}
							>
								<ArrowRight class="h-5 w-5" />
							</a>
						</div>
					{/if}
				</div>
				{#if selectedCall && selectedCall.messages.length > 0}
					<div class="text-muted-foreground mt-3 flex items-center gap-3 text-xs">
						<div class="flex items-center gap-1.5">
							<div class="bg-primary h-3 w-3 rounded-full"></div>
							<span>{m.calls_details_customer()}</span>
						</div>
						<div class="flex items-center gap-1.5">
							<div class="bg-muted border-border h-3 w-3 rounded-full border"></div>
							<span>{m.calls_details_aiassistant()}</span>
						</div>
					</div>
				{/if}
			</CardHeader>
			<CardContent>
				{#if !selectedCall}
					<SectionEmpty icon={MessageSquare} title={m.live_nocallselected()} description={m.live_selectcallhint()} />
				{:else if selectedCall.messages.length === 0}
					<div class="text-muted-foreground flex flex-col items-center justify-center py-12 text-center">
						<Spinner size="lg" class="mb-4" />
						<p>{m.live_waitingfortranscription()}</p>
						<p class="mt-1 text-sm">{m.live_transcriptionwillappear()}</p>
					</div>
				{:else}
					<MessageList messages={displayMessages} class="max-h-[500px]">
						<div class="space-y-2 px-2">
							{#each messageRows as row (row.key)}
								{#if row.kind === 'whisper'}
									<div
										class="border-muted/50 text-muted-foreground flex items-center justify-center gap-1.5 border-b border-dashed py-1.5 text-xs"
									>
										<span class="font-semibold tracking-wide uppercase">{m.whisper_label()}</span>
										<span>{row.whisperText}</span>
									</div>
								{:else if row.kind === 'handover'}
									<HandoverDivider
										variant={row.variant}
										target={row.target}
										note={row.variant === 'failed'
											? m.calls_handover_failed_note()
											: row.variant === 'teammate'
												? m.calls_handover_teammate_note()
												: m.calls_handover_live()}
									/>
								{:else}
									<ChatBubble
										content={row.content}
										role={speakerRole(row.speaker)}
										isFirstInGroup={row.isFirstInGroup}
										isLastInGroup={row.isLastInGroup}
										class={row.isFirstInGroup && row.index !== 0 ? 'mt-4' : ''}
									/>
								{/if}
							{/each}
						</div>
					</MessageList>

					{#if selectedCall.status === CallStatus.PROCESSING}
						<div class="border-border mt-4 space-y-2 border-t pt-3">
							<div class="flex scrollbar-thin gap-1.5 overflow-x-auto pb-1">
								{#each WHISPER_PRESETS as preset (preset.key)}
									<button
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
					{/if}
				{/if}

				{#if selectedCall && selectedCall.status !== CallStatus.PROCESSING}
					{@const conversationMessageCount = selectedCall.messages?.filter(isConversationMessage).length || 0}
					<div class="mt-4 grid grid-cols-1 gap-3 @xl:grid-cols-3 @xl:gap-4">
						<div class="bg-muted/30 rounded-xl p-3 text-center">
							<div class="text-foreground text-2xl font-bold">
								{formatDuration(selectedCall.duration)}
							</div>
							<div class="text-muted-foreground mt-0.5 text-xs">{m.calls_details_duration()}</div>
						</div>
						<div class="bg-muted/30 rounded-xl p-3 text-center">
							<div class="text-foreground text-2xl font-bold">
								{selectedCall.billed_cost !== undefined
									? formatCostMinor(selectedCall.billed_cost, selectedCall.currency)
									: '—'}
							</div>
							<div class="text-muted-foreground mt-0.5 text-xs">{m.calls_details_cost()}</div>
						</div>
						<div class="bg-muted/30 rounded-xl p-3 text-center">
							<div class="text-foreground text-2xl font-bold">{conversationMessageCount}</div>
							<div class="text-muted-foreground mt-0.5 text-xs">
								{conversationMessageCount === 1 ? m.calls_details_message() : m.calls_details_messagesplural()}
							</div>
						</div>
					</div>
					{#if selectedCall.error}
						<Alert variant="error" class="mt-4">{selectedCall.error}</Alert>
					{/if}
				{/if}
			</CardContent>
		</Card>
	</div>
</div>
