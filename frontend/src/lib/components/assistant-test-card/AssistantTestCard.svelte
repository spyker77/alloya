<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { onMount, untrack } from 'svelte';
	import { goto } from '$app/navigation';
	import { getPlaygroundWebSocketUrl, getToken, tryRefresh } from '$lib/api/client';
	import { queueTestCall, updateMyProfile } from '$lib/api/generated';
	import type { PlaygroundMessage } from '$lib/api/ws-types';
	import { auth } from '$lib/stores/auth.svelte';
	import { toast } from 'svelte-sonner';
	import { APP_SUBPROTOCOL, TOKEN_SUBPROTOCOL_PREFIX, AUDIO_SAMPLE_RATE } from '$lib/constants';
	import { PCMPlayer } from '$lib/utils/pcm-player';
	import { getErrorMessage } from '$lib/utils';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Spinner } from '$lib/components/ui/spinner';
	import { SegmentedControl } from '$lib/components/ui/segmented-control';
	import { MessageList } from '$lib/components/ui/message-list';
	import { ChatBubble } from '$lib/components/ui/chat-bubble';
	import { Alert } from '$lib/components/ui/alert';
	import { Phone, MessageSquare, Mic, SendHorizontal, CircleAlert } from 'lucide-svelte';

	// ── Props ──────────────────────────────────────────────────────

	interface Props {
		assistantId: string;
		onclose: () => void;
	}

	let { assistantId, onclose }: Props = $props();

	// ── State ──────────────────────────────────────────────────────

	type TestMode = 'phone' | 'chat' | 'voice';
	let testMode: TestMode = $state('phone');

	// Phone
	let testCallNumberInput = $state('');
	let isTestCalling = $state(false);

	// Connection
	let isConnected = $state(false);
	let isConnecting = $state(false);
	let wasDisconnectedUnexpectedly = $state(false);
	let disconnectReason = $state<string | null>(null);
	let userInitiatedDisconnect = false;
	let ws: WebSocket | null = null;

	// Chat
	let chatMessages: Array<{ role: 'user' | 'assistant'; content: string }> = $state([]);
	let chatInput = $state('');
	let isStreaming = $state(false);
	let streamingContent = $state('');

	// Voice
	let transcripts: Array<{ speaker: 'user' | 'assistant'; text: string }> = $state([]);
	let micContext: AudioContext | null = null;
	let mediaStream: MediaStream | null = null;
	let player: PCMPlayer | null = null;

	// ── Lifecycle ──────────────────────────────────────────────────

	onMount(() => {
		// Pre-fill phone number from user profile.
		const user = auth.getUser();
		testCallNumberInput = user?.test_call_number || '';

		return () => {
			disconnect();
		};
	});

	// Auto-connect/disconnect when switching between Chat/Voice/Phone.
	// Wrap connect/disconnect in untrack() so reactive reads inside those
	// functions (e.g. isConnecting, isConnected) are not tracked as
	// dependencies — otherwise the effect re-triggers infinitely.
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

	// ── Phone ──────────────────────────────────────────────────────

	async function handleSaveAndCall() {
		if (!testCallNumberInput.trim()) return;

		try {
			const user = await updateMyProfile({
				body: { test_call_number: testCallNumberInput.trim() },
				throwOnError: true
			});
			auth.setUser(user);
			await triggerTestCall(testCallNumberInput.trim());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
			isTestCalling = false;
		}
	}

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

	// ── WebSocket ──────────────────────────────────────────────────

	function connect(wsMode: 'chat' | 'web-call') {
		if (!assistantId || isConnecting) return;

		// Clean up any existing connection first.
		disconnect();

		// Clear stale conversation data so a fresh session starts clean.
		chatMessages = [];
		transcripts = [];
		streamingContent = '';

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

	// ── Messages ───────────────────────────────────────────────────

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
				break;

			case 'response.delta':
				if (data.content) {
					streamingContent += data.content;
				}
				break;

			case 'response.done':
				if (streamingContent || data.content) {
					chatMessages = [...chatMessages, { role: 'assistant', content: streamingContent || data.content || '' }];
				}
				isStreaming = false;
				streamingContent = '';
				break;

			case 'message.received':
				if (data.role === 'user' && data.content) {
					chatMessages = [...chatMessages, { role: 'user', content: data.content }];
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

	// ── Audio ──────────────────────────────────────────────────────

	async function startAudioCapture() {
		try {
			micContext = new AudioContext();
			mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true });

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

			player = new PCMPlayer({ sampleRate: AUDIO_SAMPLE_RATE });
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
		<CardTitle>{m.assistants_testpanel_title()}</CardTitle>
		<CardDescription>{m.assistants_testpanel_description()}</CardDescription>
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
					handleSaveAndCall();
				}}
				class="space-y-4"
			>
				<div class="space-y-2">
					<Label for="testCallNumber">{m.settings_phonenumber()} *</Label>
					<Input
						id="testCallNumber"
						type="tel"
						placeholder={m.calls_form_phonenumberplaceholder()}
						bind:value={testCallNumberInput}
						disabled={isTestCalling}
					/>
					<p class="text-muted-foreground text-xs">{m.assistants_testcallnumberhint()}</p>
				</div>
				<Button type="submit" disabled={isTestCalling || !testCallNumberInput.trim()}>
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

								<ChatBubble
									content={message.content}
									role={message.role}
									{isFirstInGroup}
									{isLastInGroup}
									class={isFirstInGroup && index !== 0 ? 'mt-4' : ''}
								/>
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

							<ChatBubble
								content={transcript.text}
								role={transcript.speaker === 'user' ? 'user' : 'assistant'}
								{isFirstInGroup}
								{isLastInGroup}
								class={isFirstInGroup && index !== 0 ? 'mt-4' : ''}
							/>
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
