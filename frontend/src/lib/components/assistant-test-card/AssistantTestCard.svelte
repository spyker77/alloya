<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { onMount, untrack } from 'svelte';
	import { goto } from '$app/navigation';
	import { getPlaygroundWebSocketUrl, getToken, tryRefresh } from '$lib/api/client';
	import { queueTestCall } from '$lib/api/generated';
	import type { Citation, PlaygroundMessage } from '$lib/api/ws-types';
	import { toast } from 'svelte-sonner';
	import { APP_SUBPROTOCOL, TOKEN_SUBPROTOCOL_PREFIX, AUDIO_OUTPUT_SAMPLE_RATE } from '$lib/constants';
	import { PCMPlayer } from '$lib/utils/pcm-player';
	import { getErrorMessage, isValidE164 } from '$lib/utils';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { PhoneInput } from '$lib/components/ui/phone-input';
	import { Label } from '$lib/components/ui/label';
	import { Spinner } from '$lib/components/ui/spinner';
	import { SegmentedControl } from '$lib/components/ui/segmented-control';
	import { MessageList } from '$lib/components/ui/message-list';
	import { ChatBubble } from '$lib/components/ui/chat-bubble';
	import { Alert } from '$lib/components/ui/alert';
	import { Phone, MessageSquare, Mic, SendHorizontal, CircleAlert, ArrowRightLeft } from 'lucide-svelte';

	interface Props {
		assistantId: string;
		onclose: () => void;
		subject?: 'assistant' | 'team';
	}

	let { assistantId, onclose, subject = 'assistant' }: Props = $props();

	type TestMode = 'phone' | 'chat' | 'voice';
	let testMode: TestMode = $state('phone');

	// Phone
	let testCallNumberInput = $state('');
	let isTestCalling = $state(false);
	const isPhoneValid = $derived(isValidE164(testCallNumberInput));

	// Connection
	let isConnected = $state(false);
	let isConnecting = $state(false);
	let wasDisconnectedUnexpectedly = $state(false);
	let disconnectReason = $state<string | null>(null);
	let userInitiatedDisconnect = false;
	let ws: WebSocket | null = null;

	// Chat
	let chatMessages: Array<{ role: 'user' | 'assistant' | 'handoff'; content: string; citations?: Citation[] }> = $state(
		[]
	);
	let streamingCitations: Citation[] = $state([]);
	let chatInput = $state('');
	let isStreaming = $state(false);
	let streamingContent = $state('');

	// Voice
	let transcripts: Array<{ speaker: 'user' | 'assistant' | 'handoff'; text: string }> = $state([]);
	let micContext: AudioContext | null = null;
	let mediaStream: MediaStream | null = null;
	let player: PCMPlayer | null = null;

	onMount(() => {
		return () => {
			disconnect();
		};
	});

	$effect(() => {
		const currentMode = testMode;

		if (currentMode === 'phone') {
			untrack(() => disconnect());
			return;
		}

		const wsMode = currentMode === 'chat' ? 'chat' : 'web-call';
		untrack(() => connect(wsMode));

		return () => {
			untrack(() => disconnect());
		};
	});

	async function triggerTestCall(phoneNumber: string) {
		if (!assistantId || !phoneNumber) return;

		isTestCalling = true;

		try {
			const newCall = await queueTestCall({
				body: { called_number: phoneNumber, assistant_id: assistantId },
				throwOnError: true
			});
			toast.success(m.assistants_testcallstarted());
			onclose();
			await goto(`/dashboard/calls/${newCall.call_id}`);
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtostarttestcall()));
		} finally {
			isTestCalling = false;
		}
	}

	function connect(wsMode: 'chat' | 'web-call') {
		if (!assistantId || isConnecting) return;

		// Clean up any existing connection first.
		disconnect();

		// Clear stale conversation data so a fresh session starts clean.
		chatMessages = [];
		transcripts = [];
		streamingContent = '';
		streamingCitations = [];

		isConnecting = true;
		userInitiatedDisconnect = false;
		wasDisconnectedUnexpectedly = false;
		disconnectReason = null;

		const wsUrl = getPlaygroundWebSocketUrl(wsMode, assistantId);
		const token = getToken();

		// Pass token via Sec-WebSocket-Protocol header (not URL) to avoid leaking in logs.
		ws = new WebSocket(wsUrl, token ? [`${TOKEN_SUBPROTOCOL_PREFIX}${token}`, APP_SUBPROTOCOL] : []);

		ws.onopen = () => {
			isConnecting = false;
			isConnected = true;

			if (wsMode === 'web-call') {
				startAudioCapture();
			}
		};

		ws.onmessage = (event) => {
			const data: PlaygroundMessage = JSON.parse(event.data);
			handleMessage(data);
		};

		ws.onerror = () => {
			isConnecting = false;
			disconnectReason = m.playground_connectionerror();
		};

		ws.onclose = (event) => {
			const wasConnected = isConnected;
			isConnected = false;
			isConnecting = false;
			stopAudioCapture();
			ws = null;

			// Auth failure before the session was established — try token refresh.
			if (!wasConnected && !userInitiatedDisconnect && (event.code === 4001 || event.code === 1006)) {
				tryRefresh()
					.then((refreshed: boolean) => {
						if (refreshed) {
							connect(wsMode);
						} else {
							wasDisconnectedUnexpectedly = true;
							disconnectReason = m.playground_authexpired();
						}
					})
					.catch(() => {
						wasDisconnectedUnexpectedly = true;
						disconnectReason = m.playground_authexpired();
					});
				return;
			}

			// Detect unexpected disconnection.
			if (wasConnected && !userInitiatedDisconnect) {
				wasDisconnectedUnexpectedly = true;
				if (!disconnectReason) {
					disconnectReason = event.code === 1000 ? m.playground_sessionended() : m.playground_connectionlost();
				}
			}
		};
	}

	function disconnect() {
		userInitiatedDisconnect = true;
		if (ws) {
			try {
				ws.send(JSON.stringify({ type: 'end' }));
			} catch {
				// Ignore send errors on disconnect.
			}
			// Detach handlers before closing to prevent ghost callbacks.
			ws.onopen = null;
			ws.onmessage = null;
			ws.onerror = null;
			ws.onclose = null;
			ws.close();
			ws = null;
		}
		isConnected = false;
		isConnecting = false;
		stopAudioCapture();
	}

	function restartSession() {
		wasDisconnectedUnexpectedly = false;
		disconnectReason = null;
		const wsMode = testMode === 'chat' ? 'chat' : 'web-call';
		connect(wsMode);
	}

	function clearAndRestart() {
		chatMessages = [];
		transcripts = [];
		streamingContent = '';
		restartSession();
	}

	function handleMessage(data: PlaygroundMessage) {
		switch (data.type) {
			case 'session.started':
				break;

			case 'transcript':
				if (data.speaker && data.text) {
					transcripts = [...transcripts, { speaker: data.speaker, text: data.text }];
				}
				break;

			case 'audio':
				if (data.audio) {
					player?.play(data.audio);
				}
				break;

			case 'user_speaking':
				break;

			case 'call_ended':
				disconnect();
				break;

			case 'response.start':
				isStreaming = true;
				streamingContent = '';
				streamingCitations = [];
				break;

			case 'response.delta':
				if (data.content) {
					streamingContent += data.content;
				}
				break;

			case 'citation':
				if (data.filename) {
					streamingCitations = [...streamingCitations, { filename: data.filename, file_id: data.file_id || '' }];
				}
				break;

			case 'response.done':
				if (streamingContent || data.content) {
					chatMessages = [
						...chatMessages,
						{
							role: 'assistant',
							content: data.content || streamingContent || '',
							citations: streamingCitations.length ? streamingCitations : undefined
						}
					];
				}
				isStreaming = false;
				streamingContent = '';
				streamingCitations = [];
				break;

			case 'message.received':
				if (data.role === 'user' && data.content) {
					chatMessages = [...chatMessages, { role: 'user', content: data.content }];
				}
				break;

			case 'handoff':
				if (data.assistant) {
					if (testMode === 'chat') {
						chatMessages = [...chatMessages, { role: 'handoff', content: data.assistant }];
					} else {
						transcripts = [...transcripts, { speaker: 'handoff', text: data.assistant }];
					}
				}
				break;

			case 'tool_call':
				break;

			case 'error':
				console.error('Server error:', data.message);
				break;
		}
	}

	function sendChatMessage() {
		if (!ws || !chatInput.trim() || isStreaming) return;

		ws.send(JSON.stringify({ type: 'message', content: chatInput }));
		chatInput = '';
	}

	async function startAudioCapture() {
		try {
			micContext = new AudioContext();
			mediaStream = await navigator.mediaDevices.getUserMedia({
				audio: {
					channelCount: 1,
					echoCancellation: true,
					noiseSuppression: true,
					autoGainControl: true
				}
			});

			const source = micContext.createMediaStreamSource(mediaStream);

			await micContext.audioWorklet.addModule('/audio-capture-processor.js');
			const workletNode = new AudioWorkletNode(micContext, 'audio-capture-processor');

			workletNode.port.onmessage = (e) => {
				if (!ws || ws.readyState !== WebSocket.OPEN) return;

				const bytes = new Uint8Array(e.data);
				const base64 = btoa(String.fromCharCode(...bytes));
				ws.send(JSON.stringify({ type: 'audio', audio: base64 }));
			};

			source.connect(workletNode);
			workletNode.connect(micContext.destination);

			player = new PCMPlayer({ sampleRate: AUDIO_OUTPUT_SAMPLE_RATE });
		} catch (err) {
			console.error('Failed to start audio capture:', err);
		}
	}

	function stopAudioCapture() {
		if (mediaStream) {
			mediaStream.getTracks().forEach((track) => track.stop());
			mediaStream = null;
		}
		if (micContext) {
			micContext.close();
			micContext = null;
		}
		player?.destroy();
		player = null;
	}
</script>

<Card>
	<CardHeader>
		<CardTitle>{subject === 'team' ? m.teams_testpanel_title() : m.assistants_testpanel_title()}</CardTitle>
		<CardDescription
			>{subject === 'team' ? m.teams_testpanel_description() : m.assistants_testpanel_description()}</CardDescription
		>
	</CardHeader>

	<CardContent class="space-y-4">
		<SegmentedControl
			segments={[
				{ id: 'phone', label: m.assistants_testpanel_phone(), icon: Phone },
				{ id: 'chat', label: m.playground_chat(), icon: MessageSquare },
				{ id: 'voice', label: m.playground_webcall(), icon: Mic }
			]}
			value={testMode}
			onchange={(id) => (testMode = id as TestMode)}
			disabled={isTestCalling}
		/>
		{#if testMode === 'phone'}
			<!-- Phone tab -->
			<form
				onsubmit={(e) => {
					e.preventDefault();
					if (isPhoneValid) triggerTestCall(testCallNumberInput.trim());
				}}
				class="space-y-4"
			>
				<div class="space-y-2">
					<Label for="testCallNumber">{m.settings_phonenumber()} *</Label>
					<PhoneInput
						id="testCallNumber"
						name="testCallNumber"
						enterkeyhint="send"
						placeholder={m.common_phone_placeholder()}
						bind:value={testCallNumberInput}
						disabled={isTestCalling}
					/>
				</div>
				<Button type="submit" disabled={isTestCalling || !isPhoneValid}>
					{#if isTestCalling}
						<Spinner size="sm" class="mr-2" />
					{/if}
					{m.assistants_starttestcall()}
				</Button>
			</form>
		{:else}
			<!-- Chat / Voice tab -->

			<!-- Disconnection banner -->
			{#if wasDisconnectedUnexpectedly && !isConnected && !isConnecting}
				<Alert variant="warning" class="mb-4">
					<div class="flex items-center justify-between gap-3">
						<div class="flex items-center gap-2">
							<CircleAlert class="text-warning h-5 w-5 shrink-0" />
							<span class="text-warning text-sm">
								{disconnectReason || m.playground_sessiondisconnected()}
							</span>
						</div>
						<div class="flex gap-2">
							<Button size="sm" variant="outline" onclick={restartSession}>
								{m.playground_reconnect()}
							</Button>
							<Button size="sm" variant="ghost" onclick={clearAndRestart}>
								{m.playground_newsession()}
							</Button>
						</div>
					</div>
				</Alert>
			{/if}

			<!-- Message list -->
			<MessageList
				messages={testMode === 'chat' ? chatMessages : transcripts}
				class="bg-muted/50 h-72 rounded-xl p-4 {testMode === 'chat' ? 'mb-4' : ''}"
			>
				{#if testMode === 'chat'}
					{#if chatMessages.length === 0 && !isStreaming}
						<div class="flex h-full flex-col items-center justify-center text-center">
							<div class="bg-primary/15 mb-4 flex h-16 w-16 items-center justify-center rounded-2xl">
								<MessageSquare class="text-primary h-8 w-8" strokeWidth={1.5} />
							</div>
							<p class="text-muted-foreground text-sm">{m.playground_nomessages()}</p>
						</div>
					{:else}
						<div class="space-y-2">
							{#each chatMessages as message, index (index)}
								{@const prevRole = chatMessages[index - 1]?.role}
								{@const nextRole = chatMessages[index + 1]?.role}
								{@const isFirstInGroup = index === 0 || prevRole !== message.role}
								{@const isLastInGroup = index === chatMessages.length - 1 || nextRole !== message.role}

								{#if message.role === 'handoff'}
									<div class="my-3 flex items-center gap-2.5" role="status" aria-live="polite">
										<span class="bg-border h-px flex-1"></span>
										<span
											class="text-muted-foreground bg-muted inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium"
										>
											<ArrowRightLeft class="h-3.5 w-3.5" strokeWidth={2} />
											{m.playground_handoff({ name: message.content })}
										</span>
										<span class="bg-border h-px flex-1"></span>
									</div>
								{:else}
									<ChatBubble
										content={message.content}
										role={message.role}
										{isFirstInGroup}
										{isLastInGroup}
										class={isFirstInGroup && index !== 0 ? 'mt-4' : ''}
									/>
								{/if}
								{#if message.role === 'assistant' && message.citations?.length}
									<div class="flex flex-wrap gap-1.5 px-3 pt-1 pb-1 text-xs">
										{#each message.citations as citation (citation.file_id || citation.filename)}
											<span
												class="bg-muted text-muted-foreground inline-flex items-center gap-1 rounded-md px-2 py-0.5"
												title={citation.file_id ? `file_id: ${citation.file_id}` : ''}
											>
												<svg viewBox="0 0 16 16" fill="currentColor" class="h-3 w-3">
													<path
														d="M3.5 1.5A1.5 1.5 0 0 1 5 0h6a1.5 1.5 0 0 1 1.5 1.5v13a1.5 1.5 0 0 1-1.5 1.5H5A1.5 1.5 0 0 1 3.5 14.5v-13zM5 1a.5.5 0 0 0-.5.5v13a.5.5 0 0 0 .5.5h6a.5.5 0 0 0 .5-.5v-13a.5.5 0 0 0-.5-.5H5z"
													/>
												</svg>
												{citation.filename}
											</span>
										{/each}
									</div>
								{/if}
							{/each}
							{#if isStreaming && streamingContent}
								<ChatBubble
									content={streamingContent + '\u258b'}
									role="assistant"
									isFirstInGroup={true}
									isLastInGroup={true}
									class="mt-4"
								/>
							{/if}
						</div>
					{/if}
				{:else if transcripts.length === 0}
					<div class="flex h-full flex-col items-center justify-center text-center">
						<div class="bg-primary/15 mb-4 flex h-16 w-16 items-center justify-center rounded-2xl">
							{#if isConnected}
								<Mic class="text-primary h-8 w-8 animate-pulse" strokeWidth={1.5} />
							{:else}
								<Mic class="text-primary h-8 w-8" strokeWidth={1.5} />
							{/if}
						</div>
						<p class="text-muted-foreground text-sm">
							{#if isConnected}
								{m.playground_listening()}
							{:else if isConnecting}
								{m.playground_connecting()}
							{:else}
								{m.playground_startwebcall()}
							{/if}
						</p>
					</div>
				{:else}
					<div class="space-y-2">
						{#each transcripts as transcript, index (index)}
							{@const prevSpeaker = transcripts[index - 1]?.speaker}
							{@const nextSpeaker = transcripts[index + 1]?.speaker}
							{@const isFirstInGroup = index === 0 || prevSpeaker !== transcript.speaker}
							{@const isLastInGroup = index === transcripts.length - 1 || nextSpeaker !== transcript.speaker}

							{#if transcript.speaker === 'handoff'}
								<div class="my-3 flex items-center gap-2.5" role="status" aria-live="polite">
									<span class="bg-border h-px flex-1"></span>
									<span
										class="text-muted-foreground bg-muted inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium"
									>
										<ArrowRightLeft class="h-3.5 w-3.5" strokeWidth={2} />
										{m.playground_handoff({ name: transcript.text })}
									</span>
									<span class="bg-border h-px flex-1"></span>
								</div>
							{:else}
								<ChatBubble
									content={transcript.text}
									role={transcript.speaker === 'user' ? 'user' : 'assistant'}
									{isFirstInGroup}
									{isLastInGroup}
									class={isFirstInGroup && index !== 0 ? 'mt-4' : ''}
								/>
							{/if}
						{/each}
					</div>
				{/if}
			</MessageList>

			<!-- Chat input (chat mode only) -->
			{#if testMode === 'chat'}
				<div class="flex gap-2">
					<Input
						bind:value={chatInput}
						placeholder={m.playground_typemessage()}
						disabled={!isConnected || isStreaming}
						class="flex-1"
						aria-label={m.whisper_inputlabel()}
						onkeydown={(e: KeyboardEvent) => {
							if (e.key === 'Enter' && !e.shiftKey) {
								e.preventDefault();
								sendChatMessage();
							}
						}}
					/>
					<Button
						size="icon"
						variant="outline"
						disabled={!isConnected || !chatInput.trim() || isStreaming}
						onclick={sendChatMessage}
						aria-label={m.whisper_send()}
					>
						{#if isStreaming}
							<Spinner size="sm" />
						{:else}
							<SendHorizontal class="h-4 w-4" />
						{/if}
					</Button>
				</div>
			{/if}
		{/if}
	</CardContent>
</Card>
