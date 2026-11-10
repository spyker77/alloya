<script lang="ts">
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import * as mShared from '#lib/i18n/messages-shared.js';
	import { closeSocket, openSocket } from '#lib/utils/socket.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { onMount, untrack } from 'svelte';
	import { goto } from '$app/navigation';
	import { getPlaygroundWebSocketUrl, getToken, tryRefresh } from '#lib/api/client.js';
	import { queueTestCall } from '#lib/api/generated/index.js';
	import { reachGoal, MetrikaGoal } from '#lib/utils/metrika.js';
	import type { PlaygroundMessage } from '#lib/api/ws-types.js';
	import { toast } from 'svelte-sonner';
	import { AUDIO_OUTPUT_SAMPLE_RATE, WS_CLOSE_AUTH_FAILED } from '#lib/constants.js';
	import { PCMPlayer, type PlaybackPosition } from '#lib/utils/pcm-player.js';
	import {
		getErrorMessage,
		groupPositions,
		isValidE164,
		resolveEndState,
		type CallEndState,
		mergeTranscriptRow
	} from '#lib/utils/index.js';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { PhoneInput } from '#lib/components/ui/phone-input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { SegmentedControl } from '#lib/components/ui/segmented-control/index.js';
	import { MessageList } from '#lib/components/ui/message-list/index.js';
	import { ChatBubble } from '#lib/components/ui/chat-bubble/index.js';
	import { Alert } from '#lib/components/ui/alert/index.js';
	import { Phone, Mic, Globe, CircleAlert, CircleCheck, ArrowRightLeft } from '@lucide/svelte';

	interface Props {
		assistantId: string;
		onclose: () => void;
		subject?: 'assistant' | 'team';
		hasConnectedSystems?: boolean;
	}

	let { assistantId, onclose, subject = 'assistant', hasConnectedSystems = false }: Props = $props();

	type TestMode = 'phone' | 'voice';
	let testMode: TestMode = $state('phone');

	let testCallNumberInput = $state('');
	let isTestCalling = $state(false);
	const isPhoneValid = $derived(isValidE164(testCallNumberInput));

	let isConnected = $state(false);
	let isConnecting = $state(false);
	let endState = $state<CallEndState>(null);
	let authRefreshAttempted = false;
	let errorHint = $state<string | null>(null);
	let micError = $state<string | null>(null);
	let userInitiatedDisconnect = false;
	let ws: WebSocket | null = null;
	let connectionId = 0;

	let transcripts: Array<{
		speaker: 'user' | 'assistant' | 'handoff';
		text: string;
		interrupted?: boolean;
		sequence?: number;
	}> = $state([]);
	let testModeNotes: string[] = $state([]);
	const transcriptPositions = $derived(groupPositions(transcripts, (entry) => entry.speaker));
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

		untrack(() => connect());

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

	async function connect() {
		if (!assistantId || isConnecting) return;

		disconnect();

		transcripts = [];

		isConnecting = true;
		userInitiatedDisconnect = false;
		endState = null;
		errorHint = null;
		micError = null;

		const connection = connectionId;
		try {
			player = new PCMPlayer({ sampleRate: AUDIO_OUTPUT_SAMPLE_RATE });
			player.onUtteranceStart = () => reportPlayback(true);
			player.onUtteranceEnd = (positions) => {
				reportPlaybackPositions(positions, false);
				reportPlayback(false);
			};
			await Promise.all([player.prepare(), startAudioCapture()]);
		} catch (err) {
			if (connection !== connectionId) return;
			const name = err instanceof DOMException ? err.name : '';
			micError =
				name === 'NotAllowedError' || name === 'SecurityError'
					? m.playground_micdenied()
					: name === 'NotFoundError'
						? m.playground_micnotfound()
						: m.playground_micerror();
			disconnect();
			return;
		}
		if (connection !== connectionId) return;

		const wsUrl = getPlaygroundWebSocketUrl(assistantId);
		const token = getToken();

		const socket = openSocket(wsUrl, token);
		ws = socket;

		ws.onopen = () => {};

		ws.onmessage = (event) => {
			if (ws !== socket) return;
			try {
				const data: PlaygroundMessage = JSON.parse(event.data);
				if (!isConnected && data.type === 'session.started') {
					isConnecting = false;
					isConnected = true;
					reachGoal(MetrikaGoal.TestCallStarted);
					authRefreshAttempted = false;
				}
				handleMessage(data);
			} catch (e) {
				console.error('Failed to parse playground message', e);
			}
		};
		ws.onerror = () => {
			if (ws !== socket) return;
			isConnecting = false;
			errorHint = m.playground_connectionerror();
		};

		ws.onclose = (event) => {
			if (ws !== socket) return;
			const wasConnected = isConnected;
			isConnected = false;
			isConnecting = false;
			stopAudioCapture();
			ws = null;

			if (!userInitiatedDisconnect && event.code === WS_CLOSE_AUTH_FAILED && !authRefreshAttempted) {
				authRefreshAttempted = true;
				tryRefresh()
					.then((refreshed: boolean) => {
						if (connection !== connectionId) return;
						if (refreshed) {
							connect();
						} else {
							endState = { kind: 'disconnected', reason: m.playground_authexpired(), retryable: false };
						}
					})
					.catch(() => {
						if (connection !== connectionId) return;
						endState = { kind: 'disconnected', reason: m.playground_authexpired(), retryable: false };
					});
				return;
			}

			endState = resolveEndState(
				endState,
				event.code,
				wasConnected,
				userInitiatedDisconnect,
				errorHint ?? m.playground_connectionlost()
			);
		};
	}

	function disconnect() {
		connectionId++;
		userInitiatedDisconnect = true;
		if (ws) {
			try {
				ws.send(JSON.stringify({ type: 'end' }));
			} catch {}
			closeSocket(ws, 'User disconnected');
			ws = null;
		}
		isConnected = false;
		isConnecting = false;
		stopAudioCapture();
	}

	function restartSession() {
		endState = null;
		errorHint = null;
		connect();
	}

	function clearAndRestart() {
		transcripts = [];
		restartSession();
	}

	function reportPlaybackPositions(positions: PlaybackPosition[], stopped: boolean) {
		if (ws?.readyState !== WebSocket.OPEN) return;
		for (const position of positions) {
			if (!position.itemId) continue;
			ws.send(
				JSON.stringify({ type: 'playback_position', item_id: position.itemId, played_ms: position.playedMs, stopped })
			);
		}
	}

	function reportPlayback(active: boolean) {
		if (ws?.readyState !== WebSocket.OPEN) return;
		ws.send(JSON.stringify({ type: 'playback', active }));
	}

	function stopPlayback() {
		reportPlaybackPositions(player?.stop() ?? [], true);
		reportPlayback(false);
	}

	function handleMessage(data: PlaygroundMessage) {
		switch (data.type) {
			case 'session.started':
				break;

			case 'test_mode':
				if (data.message) testModeNotes = [...testModeNotes.slice(-2), String(data.message)];
				break;

			case 'transcript':
				if (data.speaker && typeof data.text === 'string') {
					const msg = {
						speaker: data.speaker,
						text: data.text,
						interrupted: Boolean(data.interrupted),
						sequence: data.sequence
					};
					const merged = mergeTranscriptRow(
						transcripts,
						{ speaker: data.speaker, content: data.text, interrupted: data.interrupted, sequence: data.sequence },
						Boolean(data.replaces_open_turn),
						(row) => ({
							speaker: row.speaker,
							content: row.text,
							interrupted: row.interrupted,
							sequence: row.sequence
						}),
						msg,
						() => msg
					);
					if (merged === transcripts) break;
					transcripts = merged;
				}
				break;

			case 'audio':
				if (!data.audio) break;
				player?.play(data.audio, data.item_id ?? null);
				break;

			case 'stop_playback':
				stopPlayback();
				break;

			case 'user_speaking':
				if (data.speaking) {
					stopPlayback();
				}
				break;

			case 'call_ended': {
				endState = { kind: 'ended' };
				const drainMs = (player?.remainingPlaybackSeconds ?? 0) * 1000;
				if (drainMs > 50) {
					const endingSocket = ws;
					setTimeout(() => {
						if (ws === endingSocket) disconnect();
					}, drainMs + 150);
				} else {
					disconnect();
				}
				break;
			}

			case 'handoff':
				if (data.assistant) {
					transcripts = [...transcripts, { speaker: 'handoff', text: data.assistant }];
				}
				break;

			case 'tool_call':
				break;

			case 'error':
				console.error('Server error:', data.message);
				if (data.message) errorHint = String(data.message);
				break;
		}
	}

	async function startAudioCapture() {
		const context = new AudioContext({ sampleRate: 24000 });
		micContext = context;
		const stream = await navigator.mediaDevices.getUserMedia({
			audio: {
				channelCount: 1,
				echoCancellation: true,
				noiseSuppression: true,
				autoGainControl: true
			}
		});
		if (micContext !== context) {
			stream.getTracks().forEach((track) => track.stop());
			return;
		}
		mediaStream = stream;
		await Promise.all([
			context.audioWorklet.addModule('/audio-capture-processor.js'),
			context.state !== 'running' ? context.resume() : Promise.resolve()
		]);
		if (micContext !== context) return;

		const source = context.createMediaStreamSource(stream);
		const workletNode = new AudioWorkletNode(context, 'audio-capture-processor');
		workletNode.port.onmessage = (e) => {
			if (micContext !== context || !isConnected || !ws || ws.readyState !== WebSocket.OPEN) return;

			const bytes = new Uint8Array(e.data);
			let binary = '';
			for (let i = 0; i < bytes.length; i += 0x8000) {
				binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
			}
			ws.send(JSON.stringify({ type: 'audio', audio: btoa(binary) }));
		};
		source.connect(workletNode);
		workletNode.connect(context.destination);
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
				{ id: 'voice', label: m.playground_webcall(), icon: Globe }
			]}
			value={testMode}
			onchange={(id) => (testMode = id as TestMode)}
			disabled={isTestCalling}
		/>
		{#if testMode === 'phone'}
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
				<ActionGroup layout="stack">
					<Button type="submit" disabled={isTestCalling || !isPhoneValid}>
						{#if isTestCalling}
							<Spinner size="sm" class="mr-2" />
						{/if}
						{m.assistants_starttestcall()}
					</Button>
				</ActionGroup>
			</form>
		{:else}
			{#if hasConnectedSystems || testModeNotes.length > 0}
				<Alert variant="info" class="mb-4">
					<div class="flex items-start gap-2">
						<CircleAlert class="h-5 w-5 shrink-0" />
						<div class="space-y-1">
							{#if hasConnectedSystems}
								<p class="text-sm">{m.playground_realwrites()}</p>
							{/if}
							{#each testModeNotes as note (note)}
								<p class="text-muted-foreground text-sm">{note}</p>
							{/each}
						</div>
					</div>
				</Alert>
			{/if}

			{#if endState?.kind === 'ended' && !isConnected && !isConnecting}
				<Alert variant="info" class="mb-4">
					<div class="flex flex-wrap items-center justify-between gap-3">
						<div class="flex min-w-0 flex-1 basis-48 items-center gap-2">
							<CircleCheck class="text-info-700 h-5 w-5 shrink-0" />
							<span class="text-sm">{m.playground_sessionended()}</span>
						</div>
						<ActionGroup layout="adaptive" class="w-full sm:w-auto">
							<Button size="sm" variant="outline" onclick={clearAndRestart}>
								{m.playground_newsession()}
							</Button>
						</ActionGroup>
					</div>
				</Alert>
			{/if}

			{#if endState?.kind === 'disconnected' && !isConnected && !isConnecting}
				<Alert variant="warning" class="mb-4">
					<div class="flex flex-wrap items-center justify-between gap-3">
						<div class="flex min-w-0 flex-1 basis-48 items-center gap-2">
							<CircleAlert class="text-warning-700 h-5 w-5 shrink-0" />
							<span class="text-warning-700 text-sm">
								{endState.reason}
							</span>
						</div>
						<ActionGroup layout="adaptive" class="w-full sm:w-auto">
							{#if endState.retryable}
								<Button size="sm" variant="outline" onclick={restartSession}>
									{m.playground_reconnect()}
								</Button>
							{/if}
							<Button size="sm" variant="ghost" onclick={clearAndRestart}>
								{m.playground_newsession()}
							</Button>
						</ActionGroup>
					</div>
				</Alert>
			{/if}

			{#if micError}
				<Alert variant="error" class="mb-4">
					<div class="flex flex-wrap items-center justify-between gap-3">
						<div class="flex min-w-0 flex-1 basis-48 items-center gap-2">
							<CircleAlert class="text-error-700 h-5 w-5 shrink-0" />
							<span class="text-error-700 text-sm">{micError}</span>
						</div>
						<ActionGroup layout="adaptive" class="w-full sm:w-auto">
							<Button size="sm" variant="outline" onclick={restartSession}>
								{m.playground_micretry()}
							</Button>
						</ActionGroup>
					</div>
				</Alert>
			{/if}

			<MessageList messages={transcripts} class="bg-muted/50 h-72 rounded-xl p-4">
				{#if transcripts.length === 0}
					<div class="flex flex-1 flex-col items-center justify-center text-center">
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
							{@const position = transcriptPositions[index]}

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
									interrupted={transcript.interrupted}
									role={transcript.speaker === 'user' ? 'user' : 'assistant'}
									isFirstInGroup={position.isFirstInGroup}
									isLastInGroup={position.isLastInGroup}
									class={position.isFirstInGroup && index !== 0 ? 'mt-4' : ''}
								/>
							{/if}
						{/each}
					</div>
				{/if}
			</MessageList>
		{/if}
	</CardContent>
</Card>
