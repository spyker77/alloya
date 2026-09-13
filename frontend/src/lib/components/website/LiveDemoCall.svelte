<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import { closeSocket, openSocket } from '$lib/utils/socket';
	import * as mWebsite from '$lib/i18n/messages-website';
	const m = { ...mShared, ...mWebsite };
	import { getLocale } from '$lib/i18n/runtime';
	import { onDestroy, onMount } from 'svelte';
	import { browser } from '$app/environment';
	import { cn, getErrorMessage, isValidE164, resolveTurnPlacement } from '$lib/utils';
	import { reachGoal, MetrikaGoal } from '$lib/utils/metrika';
	import { demoCallOrb } from '$lib/stores/demo-call-orb.svelte';
	import { Button } from '$lib/components/ui/button';
	import { PhoneInput } from '$lib/components/ui/phone-input';
	import HoneypotField from '$lib/components/HoneypotField.svelte';
	import { Phone } from '@lucide/svelte';
	import {
		CallStatus,
		CALL_TERMINAL_STATUS,
		MessageKind,
		Speaker,
		PUBLIC_API_TIMEOUT_MS,
		LIVE_STREAM_UNAVAILABLE_CODE,
		WS_CLOSE_AUTH_FAILED,
		WS_CLOSE_NOT_FOUND,
		WS_CLOSE_INTERNAL_ERROR,
		type CallStatusType,
		type SpeakerType
	} from '$lib/constants';
	import { type DemoCallState } from './DemoCallDialog.svelte';
	import type { Component } from 'svelte';

	type DemoMessage = {
		speaker: SpeakerType;
		content: string;
		interrupted?: boolean;
		sequence: number;
		updated_at?: string | null;
	};
	type DemoWireMessage = Omit<DemoMessage, 'content'> & { message: string; kind: string };

	let DemoCallDialog: Component<{
		callState: DemoCallState;
		open: boolean;
		onOpenChange: (open: boolean) => void;
	}> | null = $state(null);

	interface Props {
		compact?: boolean;
		class?: string;
		context?: string;
	}

	let { compact = false, class: className, context }: Props = $props();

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
	let cancelSubmission: (() => void) | null = null;

	let dialogOpen = $state(false);
	let phoneNumber = $state('');
	const isPhoneValid = $derived(isValidE164(phoneNumber));

	function closeWebSocket() {
		if (ws) {
			closeSocket(ws, 'Demo call closed');
			ws = null;
		}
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

	function transcriptUnavailable() {
		callState.transcriptUnavailable = true;
		callState.step = 'error';
		callState.errorMessage = m.errors_serviceunavailable();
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

					const placement = resolveTurnPlacement(
						callState.messages,
						msg,
						Boolean(data.message.replaces_open_turn),
						(row) => row
					);
					if (placement.action === 'drop') return;
					callState.messages =
						placement.action === 'replace'
							? callState.messages.map((row, i) => (i === placement.index ? msg : row))
							: [...callState.messages, msg];

					if (callState.step === 'ringing') {
						callState.step = 'connected';
						demoCallOrb.start();
					}
					demoCallOrb.speak();
				} else if (data.type === 'call_ended') {
					if (data.data) applyAnalysis(data.data);
					callState.step = 'ended';
					demoCallOrb.stop();
					wsToken = '';
					closeWebSocket();
				}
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
			}
			ws = null;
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

		callState.step = 'ringing';
		callState.errorMessage = '';
		callState.transcriptUnavailable = false;
		callState.messages = [];
		callState.moodPoints = [];
		callState.summary = null;
		callState.sentiment = null;
		callState.sentimentScore = null;

		try {
			const controller = new AbortController();
			const timeout = setTimeout(() => controller.abort(), PUBLIC_API_TIMEOUT_MS);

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
				signal: controller.signal
			});

			clearTimeout(timeout);

			if (!response.ok) {
				let backendMessage = '';
				try {
					const errBody = (await response.json()) as { error?: string };
					backendMessage = (errBody?.error ?? '').trim();
				} catch {}
				throw new Error(backendMessage);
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

			reachGoal(MetrikaGoal.DemoCall);
			connectWebSocket();
		} catch (err) {
			if (cancelled || cancelSubmission !== cancel) return;
			demoCallOrb.stop();
			callState.step = 'error';
			callState.errorMessage = getErrorMessage(err, m.errors_generic()) || m.errors_generic();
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
	<form
		onsubmit={(e) => {
			e.preventDefault();
			handleSubmit();
		}}
		class={cn('flex w-full gap-3', compact ? 'flex-row' : 'flex-col sm:flex-row')}
	>
		<HoneypotField id="demo-call-fax-{instanceId}" bind:value={faxNumber} />
		<div class="flex-1">
			<label for="test-call-phone-{instanceId}" class="sr-only">{m.website_testcall_phonelabel()}</label>
			<PhoneInput
				id="test-call-phone-{instanceId}"
				bind:value={phoneNumber}
				placeholder={m.common_phone_placeholder()}
				enterkeyhint="send"
				wrapperClass={cn('text-base', compact && 'text-sm')}
				class={cn(
					'h-12 rounded-xl py-3 pr-4 shadow-[var(--shadow-inset)]',
					'focus-visible:border-primary focus-visible:ring-primary/20',
					compact && 'h-11'
				)}
			>
				{#snippet leadingIcon()}
					<Phone class="h-4.5 w-4.5" />
				{/snippet}
			</PhoneInput>
		</div>
		<Button
			type="submit"
			variant="default"
			size={compact ? 'default' : 'lg'}
			class={cn('shrink-0', !compact && 'px-8')}
			disabled={!isPhoneValid}
		>
			{m.website_testcall_submit()}
		</Button>
	</form>
	<p class={cn('text-muted-foreground mt-2', compact ? 'text-xs' : 'text-sm')}>
		{m.website_testcall_consent()}
	</p>
</div>

{#if DemoCallDialog}
	<DemoCallDialog {callState} bind:open={dialogOpen} onOpenChange={handleDialogClose} />
{/if}
