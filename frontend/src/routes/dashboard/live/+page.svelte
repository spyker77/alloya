<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';
	import { callDirectionLabel, callStatusLabel } from '$lib/i18n/lookups-dashboard';
	import { onMount } from 'svelte';
	import { SvelteMap } from 'svelte/reactivity';
	import { liveWebSocket } from '$lib/stores/websocket.svelte';
	import { AudioListenStore } from '$lib/stores/audio-listen.svelte';
	import { toast } from 'svelte-sonner';
	import { getLiveCalls, sendWhisper } from '$lib/api/generated';
	import { createResource } from '$lib/utils/resource.svelte';
	import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '$lib/components/ui/card';
	import { PageHeader } from '$lib/components/ui/page-header';
	import { Badge } from '$lib/components/ui/badge';
	import { Button } from '$lib/components/ui/button';
	import { Spinner } from '$lib/components/ui/spinner';
	import { MessageList } from '$lib/components/ui/message-list';
	import { ChatBubble } from '$lib/components/ui/chat-bubble';
	import { Input } from '$lib/components/ui/input';
	import { SectionEmpty } from '$lib/components/ui/empty-state';
	import {
		getErrorMessage,
		formatDuration,
		formatCostMinor,
		parseUTCDate,
		isConversationMessage,
		isWhisperMessage,
		getWhisperText,
		transcriptAction
	} from '$lib/utils';
	import {
		getStatusBadgeVariant,
		Speaker,
		CallStatus,
		CallDirection,
		COMPLETED_CALL_REMOVAL_DELAY_MS,
		type SpeakerType
	} from '$lib/constants';
	import { Alert } from '$lib/components/ui/alert';
	import { Phone, Send, Inbox, ExternalLink, MessageSquare, Headphones, SendHorizontal } from 'lucide-svelte';

	interface LiveCall {
		id: string;
		calledNumber: string;
		direction: string;
		status: string;
		startTime: Date;
		messages: { speaker: SpeakerType; content: string; sequence: number; created_at: string }[];
		duration?: number;
		billed_cost?: number;
		currency?: string;
		error?: string;
	}

	const liveCalls = new SvelteMap<string, LiveCall>();
	let selectedCallId = $state<string | null>(null);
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

	// Reactive WebSocket state derived from the rune-based store
	const wsState = $derived({
		status: liveWebSocket.status,
		error: liveWebSocket.error,
		reconnectAttempts: 0
	});

	// Derived state
	let selectedCall = $derived(selectedCallId ? liveCalls.get(selectedCallId) : null);
	let sortedCalls = $derived(
		Array.from(liveCalls.values()).sort((a, b) => b.startTime.getTime() - a.startTime.getTime())
	);

	let displayMessages = $derived.by(() => {
		if (!selectedCall?.messages) return [];
		return selectedCall.messages.filter((msg) => isConversationMessage(msg) || isWhisperMessage(msg));
	});

	// Memoized transcript rows + group flags in two linear passes — recomputes only when the selected call's
	// messages change, not on every render (was O(n²) {@const} slice().filter() per message per render).
	type LiveMessageRow =
		| { kind: 'whisper'; key: number; whisperText: string }
		| {
				kind: 'message';
				key: number;
				index: number;
				content: string;
				speaker: SpeakerType;
				isFirstInGroup: boolean;
				isLastInGroup: boolean;
		  };
	let messageRows = $derived.by((): LiveMessageRow[] => {
		const rows: LiveMessageRow[] = displayMessages.map((msg, index) =>
			isWhisperMessage(msg)
				? { kind: 'whisper', key: msg.sequence, whisperText: getWhisperText(msg) }
				: {
						kind: 'message',
						key: msg.sequence,
						index,
						content: msg.content,
						speaker: msg.speaker,
						isFirstInGroup: false,
						isLastInGroup: false
					}
		);
		let prevSpeaker: SpeakerType | null = null;
		for (const row of rows) {
			if (row.kind !== 'message') continue;
			row.isFirstInGroup = prevSpeaker !== row.speaker;
			prevSpeaker = row.speaker;
		}
		let nextSpeaker: SpeakerType | null = null;
		for (let i = rows.length - 1; i >= 0; i--) {
			const row = rows[i];
			if (row.kind !== 'message') continue;
			row.isLastInGroup = nextSpeaker !== row.speaker;
			nextSpeaker = row.speaker;
		}
		return rows;
	});

	// Disconnect audio when selected call changes or ends
	$effect(() => {
		const call = selectedCall;
		if (audioListen?.isListening) {
			if (!call || call.status !== CallStatus.PROCESSING) {
				audioListen.disconnect();
			}
		}
	});

	// Unsubscribe functions
	let unsubscribers: Array<() => void> = [];
	// Track pending removal timeouts so they can be cleared on unmount.
	let removalTimeouts: ReturnType<typeof setTimeout>[] = [];

	function setupEventHandlers() {
		unsubscribers.push(
			liveWebSocket.on('call_started', (event) => {
				const rawMessages = event.data.messages || [];
				const newCall: LiveCall = {
					id: event.call_id,
					calledNumber: event.data.called_number || m.common_unknown(),
					direction: event.data.direction || CallDirection.OUTGOING,
					status: event.data.status || CallStatus.PROCESSING,
					startTime: event.data.started_at ? parseUTCDate(event.data.started_at) : new Date(event.timestamp),
					messages: rawMessages.map((m, i) => ({
						speaker: m.speaker as SpeakerType,
						content: m.message,
						sequence: i,
						created_at: new Date().toISOString()
					}))
				};
				liveCalls.set(event.call_id, newCall);

				if (!selectedCallId) {
					selectedCallId = event.call_id;
				}
			})
		);

		unsubscribers.push(
			liveWebSocket.on('transcript_update', (event) => {
				const call = liveCalls.get(event.call_id);
				if (call) {
					const lastMessage = call.messages[call.messages.length - 1];
					const content = event.message.message || '';
					const action = transcriptAction(lastMessage?.speaker, lastMessage?.content, event.message.speaker, content);
					if (action === 'skip') return;

					const newMessage = {
						speaker: event.message.speaker as SpeakerType,
						content,
						sequence: action === 'replace' && lastMessage ? lastMessage.sequence : call.messages.length,
						created_at: new Date().toISOString()
					};
					// New call object to trigger Svelte reactivity; replace the prior partial on a growing-prefix extension.
					const updatedCall: LiveCall = {
						...call,
						messages:
							action === 'replace' ? [...call.messages.slice(0, -1), newMessage] : [...call.messages, newMessage]
					};
					liveCalls.set(event.call_id, updatedCall);
				}
			})
		);

		unsubscribers.push(
			liveWebSocket.on('call_ended', (event) => {
				const call = liveCalls.get(event.call_id);
				if (call) {
					// Create a new call object to trigger Svelte reactivity
					const updatedCall: LiveCall = {
						...call,
						status: event.data.status || CallStatus.COMPLETED,
						duration: event.data.duration ?? call.duration,
						billed_cost: event.data.billed_cost ?? call.billed_cost,
						currency: event.data.currency ?? call.currency,
						error: event.data.error || call.error
					};
					liveCalls.set(event.call_id, updatedCall);

					if (event.data.error) {
						toast.error(m.live_callendedwitherror({ error: event.data.error }), {
							id: `call-ended:${event.call_id}`
						});
					} else {
						toast.success(m.live_callcompleted({ duration: formatDuration(event.data.duration || 0) }), {
							id: `call-ended:${event.call_id}`
						});
					}

					// Remove completed calls after a delay
					const timeoutId = setTimeout(() => {
						removalTimeouts = removalTimeouts.filter((id) => id !== timeoutId);
						liveCalls.delete(event.call_id);
						if (selectedCallId === event.call_id) {
							selectedCallId = sortedCalls[0]?.id || null;
						}
					}, COMPLETED_CALL_REMOVAL_DELAY_MS);
					removalTimeouts.push(timeoutId);
				}
			})
		);

		unsubscribers.push(
			liveWebSocket.on('active_calls', (event) => {
				event.calls.forEach((callData) => {
					if (!liveCalls.has(callData.call_id)) {
						const rawMessages = (callData.messages as Array<{ speaker: string; message: string }>) || [];
						liveCalls.set(callData.call_id, {
							id: callData.call_id,
							calledNumber: (callData.called_number as string) || m.common_unknown(),
							direction: (callData.direction as string) || CallDirection.OUTGOING,
							status: (callData.status as string) || CallStatus.PROCESSING,
							startTime: callData.started_at ? parseUTCDate(callData.started_at as string) : new Date(event.timestamp),
							messages: rawMessages.map((m, i) => ({
								speaker: m.speaker as SpeakerType,
								content: m.message,
								sequence: i,
								created_at: new Date().toISOString()
							}))
						});
					}
				});
			})
		);

		unsubscribers.push(
			liveWebSocket.on('whisper_sent', (_event) => {
				// Intentionally empty: transcript_update already handles the
				// [WHISPER] message via update_call_messages() on the backend.
			})
		);
	}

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

	async function fetchLiveCallsFromRest() {
		// Fetch current live calls from REST API as source of truth.
		// This handles reconnection scenarios where WebSocket state may be stale.
		try {
			const calls = await getLiveCalls({ throwOnError: true });
			const newMap = new Map<string, LiveCall>();

			for (const callData of calls) {
				const rawMessages = callData.messages || [];
				newMap.set(callData.call_id, {
					id: callData.call_id,
					calledNumber: callData.called_number || m.common_unknown(),
					direction: callData.direction || CallDirection.OUTGOING,
					status: CallStatus.PROCESSING,
					startTime: callData.started_at ? parseUTCDate(callData.started_at) : new Date(),
					messages: rawMessages.map((m, i) => ({
						speaker: m.speaker as SpeakerType,
						content: m.message,
						sequence: i,
						created_at: new Date().toISOString()
					}))
				});
			}

			liveCalls.clear();
			for (const [id, call] of newMap) {
				liveCalls.set(id, call);
			}

			// Auto-select first call if none selected
			if (!selectedCallId && liveCalls.size > 0) {
				selectedCallId = Array.from(liveCalls.keys())[0];
			}
		} catch (err) {
			console.error('Failed to fetch live calls:', err);
			toast.error(m.errors_loadingdata());
		}
	}

	onMount(() => {
		setupEventHandlers();
		fetchLiveCallsFromRest();

		// Re-fetch stale data after WebSocket reconnection (events may have been lost).
		const unsubReconnect = liveWebSocket.on('reconnected', () => {
			fetchLiveCallsFromRest();
		});

		// Tick the elapsed timer every second
		const timerInterval = setInterval(() => {
			now = Date.now();
		}, 1000);

		return () => {
			clearInterval(timerInterval);
			removalTimeouts.forEach(clearTimeout);
			removalTimeouts = [];
			unsubReconnect();
			unsubscribers.forEach((unsub) => unsub());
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
					<span class="text-destructive text-sm">{m.live_disconnected()}</span>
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

	<!-- Main Content -->
	<div class="grid gap-6 lg:grid-cols-3">
		<!-- Calls List -->
		<Card class="lg:col-span-1">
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
								onclick={() => (selectedCallId = call.id)}
							>
								<div class="flex items-center gap-3">
									<div
										class="flex h-10 w-10 shrink-0 items-center justify-center rounded-full {call.direction ===
										CallDirection.OUTGOING
											? 'bg-success/10'
											: 'bg-info/10'}"
									>
										{#if call.direction === CallDirection.OUTGOING}
											<Send class="text-success h-5 w-5" />
										{:else}
											<Inbox class="text-info h-5 w-5" />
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
												<Badge variant={getStatusBadgeVariant(call.status)} class="px-1.5 py-0 text-[10px]">
													{callStatusLabel(call.status)}
												</Badge>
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

		<!-- Transcription View -->
		<Card class="lg:col-span-2">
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
							<Badge variant={getStatusBadgeVariant(selectedCall.status)}>
								{callStatusLabel(selectedCall.status)}
							</Badge>
							<a
								href="/dashboard/calls/{selectedCall.id}"
								class="text-muted-foreground hover:text-foreground transition-colors"
								title={m.live_viewdetails()}
							>
								<ExternalLink class="h-5 w-5" />
							</a>
						</div>
					{/if}
				</div>
				<!-- Legend -->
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
								{:else}
									<ChatBubble
										content={row.content}
										role={row.speaker === Speaker.CALLER ? 'caller' : 'assistant'}
										isFirstInGroup={row.isFirstInGroup}
										isLastInGroup={row.isLastInGroup}
										class={row.isFirstInGroup && row.index !== 0 ? 'mt-4' : ''}
									/>
								{/if}
							{/each}
						</div>
					</MessageList>

					<!-- Whisper input panel -->
					{#if selectedCall.status === CallStatus.PROCESSING}
						<div class="border-border mt-4 space-y-2 border-t pt-3">
							<!-- Preset pills -->
							<div class="scrollbar-thin flex gap-1.5 overflow-x-auto pb-1">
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
							<!-- Text input + send -->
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

				<!-- Call ended summary — mirrors Call Detail stats grid -->
				{#if selectedCall && selectedCall.status !== CallStatus.PROCESSING}
					{@const conversationMessageCount = selectedCall.messages?.filter(isConversationMessage).length || 0}
					<div class="mt-4 grid grid-cols-3 gap-4">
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
