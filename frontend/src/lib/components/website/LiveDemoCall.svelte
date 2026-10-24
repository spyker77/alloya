<script lang="ts">
	import * as mShared from '#lib/i18n/messages-shared.js';
	import { closeSocket, openSocket } from '#lib/utils/socket.js';
	import * as mWebsite from '#lib/i18n/messages-website.js';
	const m = { ...mShared, ...mWebsite };
	import { getLocale } from '#lib/i18n/runtime.js';
	import { onDestroy, onMount } from 'svelte';
	import { browser } from '$app/env';
	import { cn, isValidE164, mergeTranscriptRow } from '#lib/utils/index.js';
	import { reachGoal, MetrikaGoal } from '#lib/utils/metrika.js';
	import { demoCallOrb } from '#lib/stores/demo-call-orb.svelte.js';
	import DemoCallForm from './DemoCallForm.svelte';
	import {
		CallStatus,
		CALL_TERMINAL_STATUS,
		MessageKind,
		Speaker,
		PUBLIC_API_TIMEOUT_MS,
		BASE_RECONNECT_DELAY_MS,
		MAX_RECONNECT_ATTEMPTS,
		MAX_RECONNECT_DELAY_MS,
		LIVE_STREAM_UNAVAILABLE_CODE,
		WS_CLOSE_AUTH_FAILED,
		WS_CLOSE_NOT_FOUND,
		WS_CLOSE_INTERNAL_ERROR,
		type CallStatusType
	} from '#lib/constants.js';
	import { type DemoCallState, type DemoTranscriptMessage } from './DemoCallDialog.svelte';
	import type { Component } from 'svelte';

	type DemoMessage = DemoTranscriptMessage & { sequence: number; updated_at?: string | null };

	type DemoWireMessage = Omit<DemoMessage, 'content'> & { message: string; kind: string };

	let DemoCallDialog: Component<{
		callState: DemoCallState;
		open: boolean;
		onOpenChange: (open: boolean) => void;
	}> | null = $state(null);

	interface Props {
		class?: string;
		context?: string;
	}

	let { class: className, context }: Props = $props();

	let instanceId = $state('');
	let faxNumber = $state('');
	let renderedAtMs: number | undefined;
	onMount(() => {
		instanceId = Math.random().toString(36).slice(2, 8);
		renderedAtMs = Date.now();
		document.addEventListener('visibilitychange', reconnectOnReturn);
		return () => document.removeEventListener('visibilitychange', reconnectOnReturn);
	});

	function reconnectOnReturn() {
		if (document.visibilityState !== 'visible') return;
		if (!callId || !wsToken || !['ringing', 'connected', 'ended'].includes(callState.step)) return;
		connectWebSocket();
	}

	const callState: Omit<DemoCallState, 'messages'> & { messages: DemoMessage[] } = $state({
		step: 'idle',
		errorMessage: '',
		transcriptUnavailable: false,
		messages: [],
		moodPoints: [],
		summary: null,
		sentiment: null,
		sentimentScore: null
	});

	let ws: WebSocket | null = null;
	let callId = '';
	let wsToken = '';
	let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
	let reconnectAttempts = 0;
	let cancelSubmission: (() => void) | null = null;
	let conversationTracked = false;

	let dialogOpen = $state(false);
	let phoneNumber = $state('');
	const isPhoneValid = $derived(isValidE164(phoneNumber));

	function cancelReconnect() {
		if (reconnectTimer) {
			clearTimeout(reconnectTimer);
			reconnectTimer = null;
		}
	}

	function closeWebSocket() {
		cancelReconnect();
		if (ws) {
			closeSocket(ws, 'Demo call closed');
			ws = null;
		}
	}

	function reconnectAfterDrop() {
		if (reconnectTimer || !callId || !wsToken || reconnectAttempts >= MAX_RECONNECT_ATTEMPTS) return;
		const delay = Math.min(BASE_RECONNECT_DELAY_MS * 2 ** reconnectAttempts, MAX_RECONNECT_DELAY_MS);
		reconnectAttempts += 1;
		reconnectTimer = setTimeout(() => {
			reconnectTimer = null;
			connectWebSocket();
		}, delay);
	}

	function publicMessage(message: DemoWireMessage): DemoMessage | null {
		if (
			message.kind !== MessageKind.SPEECH ||
			!Number.isInteger(message.sequence) ||
			(message.speaker !== Speaker.CALLER &&
				message.speaker !== Speaker.ASSISTANT &&
				message.speaker !== Speaker.OPERATOR)
		)
			return null;

		return {
			speaker: message.speaker,
			content: message.message,
			interrupted: Boolean(message.interrupted),
			sequence: message.sequence,
			created_at: message.created_at,
			updated_at: message.updated_at
		};
	}

	function applyAnalysis(data: {
		summary?: string | null;
		sentiment?: string | null;
		sentiment_score?: number | null;
		mood_curve?: DemoCallState['moodPoints'] | null;
	}) {
		callState.summary = data.summary ?? null;
		callState.sentiment = data.sentiment ?? null;
		callState.sentimentScore = data.sentiment_score ?? null;
		callState.moodPoints = data.mood_curve ?? [];
	}

	function trackConversation() {
		if (conversationTracked) return;
		let callerSpoke = false;
		for (const message of callState.messages) {
			if (!message.content.trim()) continue;
			if (message.speaker === Speaker.CALLER) callerSpoke = true;
			else if (callerSpoke && message.speaker === Speaker.ASSISTANT) {
				conversationTracked = true;
				reachGoal(MetrikaGoal.DemoCallConversation);
				return;
			}
		}
	}

	function transcriptUnavailable() {
		callState.transcriptUnavailable = true;
		demoCallOrb.stop();
		wsToken = '';
		closeWebSocket();
	}

	function connectWebSocket() {
		if (!browser) return;

		closeWebSocket();

		const baseUrl = window.location.origin.replace(/^http/, 'ws');
		const wsUrl = `${baseUrl}/api/live/ws/demo/${callId}`;

		const socket = openSocket(wsUrl, wsToken);
		ws = socket;

		socket.onmessage = (event) => {
			if (ws !== socket) return;
			try {
				const data = JSON.parse(event.data);
				if (data.call_id !== callId) return;

				if (data.type === 'call_snapshot') {
					if (!data.found || !data.call) {
						transcriptUnavailable();
						return;
					}
					reconnectAttempts = 0;
					callState.transcriptUnavailable = false;
					callState.messages = (data.call.messages as DemoWireMessage[])
						.map(publicMessage)
						.filter((row): row is DemoMessage => row !== null)
						.sort((a, b) => a.sequence - b.sequence);
					applyAnalysis(data.call);
					if (CALL_TERMINAL_STATUS[data.call.status as CallStatusType] === true) {
						callState.step = 'ended';
						demoCallOrb.stop();
					} else if (data.call.status === CallStatus.PROCESSING) {
						callState.step = 'connected';
						demoCallOrb.start();
					}
				} else if (data.type === 'transcript_update' && data.message) {
					const msg = publicMessage(data.message);
					if (!msg) return;

					const messages = mergeTranscriptRow(
						callState.messages,
						msg,
						Boolean(data.message.replaces_open_turn),
						(row) => row,
						msg,
						(current) => ({ ...msg, created_at: current.created_at ?? msg.created_at })
					);
					if (messages === callState.messages) return;
					callState.messages = messages;

					if (callState.step === 'ringing') {
						callState.step = 'connected';
						demoCallOrb.start();
					}
					demoCallOrb.speak();
				} else if (data.type === 'call_ended') {
					if (data.data) applyAnalysis(data.data);
					callState.step = 'ended';
					callState.transcriptUnavailable = false;
					demoCallOrb.stop();
					wsToken = '';
					closeWebSocket();
				}
				trackConversation();
			} catch {}
		};

		socket.onerror = () => {};

		socket.onclose = (event) => {
			if (ws !== socket) return;
			if (event.code === 1000 && callState.step === 'ended') wsToken = '';
			if (
				[LIVE_STREAM_UNAVAILABLE_CODE, WS_CLOSE_AUTH_FAILED, WS_CLOSE_NOT_FOUND, WS_CLOSE_INTERNAL_ERROR].includes(
					event.code
				)
			) {
				transcriptUnavailable();
				ws = null;
				return;
			}
			ws = null;
			if (wsToken) {
				callState.transcriptUnavailable = true;
				demoCallOrb.stop();
				reconnectAfterDrop();
			}
		};
	}

	async function requestDemoCancellation(data: { call_id: string; ws_token: string }) {
		try {
			await fetch(`/api/live/demo/${data.call_id}/cancel`, {
				method: 'POST',
				credentials: 'omit',
				headers: { Authorization: `Bearer ${data.ws_token}` },
				signal: AbortSignal.timeout(PUBLIC_API_TIMEOUT_MS)
			});
		} catch {}
	}

	async function submitDemoCall() {
		if (!browser) return;
		let data: { call_id: string; ws_token: string } | null = null;
		let cancelled = false;
		const cancel = () => {
			if (cancelled) return;
			cancelled = true;
			if (data) void requestDemoCancellation(data);
		};
		cancelSubmission = cancel;
		reconnectAttempts = 0;

		callState.step = 'ringing';
		callState.errorMessage = '';
		callState.transcriptUnavailable = false;
		callState.messages = [];
		callState.moodPoints = [];
		callState.summary = null;
		callState.sentiment = null;
		callState.sentimentScore = null;

		try {
			const response = await fetch('/demo-call', {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({
					phone_number: phoneNumber,
					...(context && { context }),
					locale: getLocale(),
					fax_number: faxNumber,
					rendered_at_ms: renderedAtMs
				}),
				signal: AbortSignal.timeout(PUBLIC_API_TIMEOUT_MS)
			});

			if (!response.ok) {
				let backendMessage = '';
				try {
					const errBody = (await response.json()) as { error?: string };
					backendMessage = (errBody?.error ?? '').trim();
				} catch {}
				if (cancelled || cancelSubmission !== cancel) return;
				callState.step = 'error';
				callState.errorMessage =
					response.status >= 500
						? m.website_testcall_unavailable()
						: backendMessage || m.website_testcall_unavailable();
				return;
			}

			data = await response.json();
			if (!data) return;
			if (cancelled) {
				await requestDemoCancellation(data);
				return;
			}
			if (cancelSubmission !== cancel) return;
			callId = data.call_id;
			wsToken = data.ws_token;

			reachGoal(MetrikaGoal.DemoCallRequested);
			connectWebSocket();
		} catch {
			if (cancelled || cancelSubmission !== cancel) return;
			demoCallOrb.stop();
			callState.step = 'error';
			callState.errorMessage = m.website_testcall_unavailable();
		}
	}

	function resetDemoCall() {
		demoCallOrb.stop();
		closeWebSocket();
		callState.step = 'idle';
		callState.errorMessage = '';
		callState.messages = [];
		callState.moodPoints = [];
		callState.summary = null;
		callState.sentiment = null;
		callState.sentimentScore = null;
		callId = '';
		wsToken = '';
		conversationTracked = false;
	}

	async function handleSubmit() {
		if (!isPhoneValid) return;
		if (!DemoCallDialog) {
			const mod = await import('./DemoCallDialog.svelte');
			DemoCallDialog = mod.default;
		}
		dialogOpen = true;
		await submitDemoCall();
	}

	function handleDialogClose(open: boolean) {
		if (!open) {
			if (callState.step === 'ringing') cancelSubmission?.();
			cancelSubmission = null;
			resetDemoCall();
		}
	}

	onDestroy(() => {
		cancelSubmission = null;
		demoCallOrb.stop();
		closeWebSocket();
	});
</script>

<div class={cn('mx-auto mt-10 w-full max-w-2xl', className)} data-live-demo-call>
	<DemoCallForm {instanceId} bind:faxNumber bind:phoneNumber onsubmit={handleSubmit} />
</div>

{#if DemoCallDialog}
	<DemoCallDialog {callState} bind:open={dialogOpen} onOpenChange={handleDialogClose} />
{/if}
