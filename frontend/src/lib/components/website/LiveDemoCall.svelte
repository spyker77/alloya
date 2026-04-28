<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { getLocale } from '$lib/i18n/runtime';
	import { onDestroy } from 'svelte';
	import { browser } from '$app/environment';
	import { cn, isConversationMessage, isValidE164 } from '$lib/utils';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Phone } from 'lucide-svelte';
	import { PUBLIC_API_TIMEOUT_MS, TOKEN_SUBPROTOCOL_PREFIX, APP_SUBPROTOCOL, type SpeakerType } from '$lib/constants';
	import DemoCallDialog, { type DemoCallState } from './DemoCallDialog.svelte';

	interface Props {
		compact?: boolean;
		class?: string;
		context?: string;
	}

	let { compact = false, class: className, context }: Props = $props();

	// Unique ID per instance to avoid duplicate HTML IDs when multiple
	// funnels are on the same page (WCAG 4.1.1).
	const instanceId = Math.random().toString(36).slice(2, 8);

	// Demo call lifecycle state + WebSocket plumbing, inlined here rather
	// than split into a shared store module: only this component and
	// DemoCallDialog touch it, and each LiveDemoCall instance has its own
	// copy anyway, so a wrapper class adds nothing but ceremony.
	const callState: DemoCallState = $state({
		step: 'idle',
		errorMessage: '',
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
	let phoneNumber = $state('');
	const isPhoneValid = $derived(isValidE164(phoneNumber.replace(/\s/g, '')));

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

		// Defensive: if a previous WS is still alive (e.g., rapid resubmit
		// before handleDialogClose runs), tear it down so we don't leak an
		// orphan connection whose onmessage keeps mutating callState.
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

					callState.messages = [...callState.messages, msg];

					if (callState.step === 'ringing') {
						callState.step = 'connected';
					}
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
					closeWebSocket();
				}
			} catch {
				// Ignore malformed messages.
			}
		};

		ws.onerror = () => {
			// Silently ignore — the ringing state still works without the transcript.
		};

		ws.onclose = () => {
			ws = null;
		};
	}

	async function submitDemoCall() {
		if (!browser) return;

		callState.step = 'ringing';
		callState.errorMessage = '';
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
					phone_number: phoneNumber.replace(/\s/g, ''),
					...(context && { context }),
					locale: getLocale()
				}),
				signal: controller.signal
			});

			clearTimeout(timeout);

			if (!response.ok) {
				throw new Error('Demo call failed');
			}

			const data: { call_id: string; ws_token: string } = await response.json();
			callId = data.call_id;
			wsToken = data.ws_token;

			connectWebSocket();
		} catch {
			callState.step = 'error';
			callState.errorMessage = m.errors_generic();
		}
	}

	function resetDemoCall() {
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
		dialogOpen = true;
		await submitDemoCall();
	}

	function handleDialogClose(open: boolean) {
		if (!open) {
			resetDemoCall();
		}
	}

	onDestroy(closeWebSocket);
</script>

<div class={cn('w-full', className)} data-live-demo-call>
	<form
		onsubmit={(e) => {
			e.preventDefault();
			handleSubmit();
		}}
		class={cn('flex w-full gap-3', compact ? 'flex-row' : 'flex-col sm:flex-row')}
	>
		<div class="relative flex-1">
			<Phone
				class="text-muted-foreground pointer-events-none absolute top-1/2 left-3.5 h-4.5 w-4.5 -translate-y-1/2"
				aria-hidden="true"
			/>
			<label for="test-call-phone-{instanceId}" class="sr-only">{m.website_testcall_phoneplaceholder()}</label>
			<Input
				id="test-call-phone-{instanceId}"
				type="tel"
				bind:value={phoneNumber}
				placeholder={m.website_testcall_phoneplaceholder()}
				aria-label={m.website_testcall_phoneplaceholder()}
				class={cn(
					'h-12 rounded-xl py-3 pr-4 pl-11 text-base shadow-[var(--shadow-inset)]',
					'focus-visible:border-primary focus-visible:ring-primary/20',
					compact && 'h-11 text-sm'
				)}
			/>
		</div>
		<Button
			type="submit"
			variant="gradient"
			size={compact ? 'default' : 'lg'}
			class={cn('shrink-0 rounded-xl', !compact && 'px-8')}
			disabled={!isPhoneValid}
		>
			{m.website_testcall_submit()}
		</Button>
	</form>
	<p class={cn('text-muted-foreground mt-2', compact ? 'text-xs' : 'text-sm')}>
		{m.website_testcall_consent()}
	</p>
</div>

<DemoCallDialog {callState} bind:open={dialogOpen} onOpenChange={handleDialogClose} />
