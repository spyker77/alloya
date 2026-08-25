<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mWebsite from '$lib/i18n/messages-website';
	const m = { ...mShared, ...mWebsite };
	import { getLocale } from '$lib/i18n/runtime';
	import { onDestroy, onMount } from 'svelte';
	import { browser } from '$app/environment';
	import { cn, getErrorMessage, isConversationMessage, isValidE164 } from '$lib/utils';
	import { reachGoal, MetrikaGoal } from '$lib/utils/metrika';
	import { demoCallOrb } from '$lib/stores/demo-call-orb.svelte';
	import { Button } from '$lib/components/ui/button';
	import { PhoneInput } from '$lib/components/ui/phone-input';
	import HoneypotField from '$lib/components/HoneypotField.svelte';
	import { Phone } from 'lucide-svelte';
	import {
		PUBLIC_API_TIMEOUT_MS,
		TOKEN_SUBPROTOCOL_PREFIX,
		APP_SUBPROTOCOL,
		LIVE_STREAM_UNAVAILABLE_CODE,
		type SpeakerType
	} from '$lib/constants';
	import { type DemoCallState } from './DemoCallDialog.svelte';
	import type { Component } from 'svelte';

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

	// Unique ID per instance — generated client-side after mount so SSR and
	// initial-hydration markup match (avoids hydration-mismatch warnings when
	// multiple funnels render on the same page; WCAG 4.1.1).
	let instanceId = $state('');
	let faxNumber = $state(''); // honeypot — bound by HoneypotField
	let renderedAtMs: number | undefined;
	onMount(() => {
		instanceId = Math.random().toString(36).slice(2, 8);
		renderedAtMs = Date.now();
		document.addEventListener('visibilitychange', reconnectOnReturn);
		return () => document.removeEventListener('visibilitychange', reconnectOnReturn);
	});

	function reconnectOnReturn() {
		if (document.visibilityState !== 'visible') return;
		if (ws !== null || !callId) return;
		if (callState.step !== 'ringing' && callState.step !== 'connected') return;
		connectWebSocket();
	}

	const callState: DemoCallState = $state({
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

	let dialogOpen = $state(false);
	// PhoneInput canonicalises to E.164 internally, so this is already
	// "+79991234567" with no whitespace.
	let phoneNumber = $state('');
	const isPhoneValid = $derived(isValidE164(phoneNumber));

	function closeWebSocket() {
		if (ws) {
			ws.onmessage = null;
			ws.onerror = null;
			ws.onclose = null;
			ws.close(1000);
			ws = null;
		}
	}

	function connectWebSocket() {
		if (!browser) return;

		closeWebSocket();

		const baseUrl = window.location.origin.replace(/^http/, 'ws');
		const wsUrl = `${baseUrl}/api/live/ws/demo/${callId}`;

		ws = new WebSocket(wsUrl, [`${TOKEN_SUBPROTOCOL_PREFIX}${wsToken}`, APP_SUBPROTOCOL]);

		ws.onmessage = (event) => {
			try {
				const data = JSON.parse(event.data);

				if (data.type === 'transcript_update' && data.message) {
					const speaker = data.message.speaker as SpeakerType;
					const msg = { speaker, content: data.message.message };

					if (!isConversationMessage(msg)) return;

					const last = callState.messages[callState.messages.length - 1];
					if (last?.speaker === speaker && last.content === msg.content) return;
					const replace = Boolean(data.message.replaces_open_turn) && last?.speaker === speaker;
					callState.messages = replace ? [...callState.messages.slice(0, -1), msg] : [...callState.messages, msg];

					if (callState.step === 'ringing') {
						callState.step = 'connected';
						demoCallOrb.start();
					}
					demoCallOrb.speak();
				} else if (data.type === 'call_ended') {
					// Extract post-call analysis from the event payload.
					if (data.data) {
						callState.summary = data.data.summary ?? null;
						callState.sentiment = data.data.sentiment ?? null;
						callState.sentimentScore = data.data.sentiment_score ?? null;
						if (data.data.mood_curve?.length) {
							callState.moodPoints = data.data.mood_curve;
						}
					}
					callState.step = 'ended';
					demoCallOrb.stop();
					closeWebSocket();
				}
			} catch {
				// Ignore malformed messages.
			}
		};

		ws.onerror = () => {
			// Silently ignore — the ringing state still works without the transcript.
		};

		ws.onclose = (event) => {
			if (event.code === LIVE_STREAM_UNAVAILABLE_CODE) {
				callState.transcriptUnavailable = true;
			}
			ws = null;
		};
	}

	async function submitDemoCall() {
		if (!browser) return;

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
				} catch {
					// non-JSON body → fall through with empty message
				}
				throw new Error(backendMessage);
			}

			const data: { call_id: string; ws_token: string } = await response.json();
			callId = data.call_id;
			wsToken = data.ws_token;

			reachGoal(MetrikaGoal.DemoCall);
			connectWebSocket();
		} catch (err) {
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
			resetDemoCall();
		}
	}

	onDestroy(() => {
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
