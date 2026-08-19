<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';
	import { callCostLabel, callEndReasonLabel } from '$lib/i18n/lookups-dashboard';
	import { getLocale } from '$lib/i18n/runtime';
	import { callCounterparty, callOwnNumber } from '$lib/utils/conversation';
	import { page } from '$app/state';
	import { findMessageIndexByOffset, CALL_MOMENT_PARAM } from '$lib/utils/call-deeplink';
	import { cancelCall, getAssistant, getCall, getCallRecording, hangupCall, sendWhisper } from '$lib/api/generated';
	import type {
		AssistantResponse as Assistant,
		CallResponse as Call,
		MessageResponse as CallMessage,
		MoodPointResponse as MoodPoint
	} from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { liveWebSocket } from '$lib/stores/websocket.svelte';
	import { createResource } from '$lib/utils/resource.svelte';
	import { Button } from '$lib/components/ui/button';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { StatusBadge } from '$lib/components/ui/status-badge';
	import { MoodSection } from '$lib/components/ui/mood-section';
	import { SummarySection } from '$lib/components/ui/summary-section';
	import { RecordingSection } from '$lib/components/ui/recording-section';
	import { Spinner } from '$lib/components/ui/spinner';
	import { MessageList } from '$lib/components/ui/message-list';
	import { Alert } from '$lib/components/ui/alert';
	import { ChatBubble } from '$lib/components/ui/chat-bubble';
	import { PageHeader } from '$lib/components/ui/page-header';
	import { Dialog } from '$lib/components/ui/dialog';
	import { Avatar } from '$lib/components/ui/avatar';
	import { SectionEmpty } from '$lib/components/ui/empty-state';
	import { HandoverDivider } from '$lib/components/ui/handover-divider';
	import {
		downloadBlob,
		getErrorMessage,
		formatDate,
		formatDuration,
		formatLatency,
		formatRelativeTime,
		parseUTCDate,
		isConversationMessage,
		isDisplayableMessage,
		buildTranscriptRows,
		copyText,
		computeAllOffsets,
		findActiveMessageIndex,
		buildMoodSyncData,
		formatCostMinor,
		type MessageOffset,
		speakerRole
	} from '$lib/utils';
	import {
		Speaker,
		CallStatus,
		CallDirection,
		COPY_FEEDBACK_DURATION_MS,
		LIVE_TIMER_INTERVAL_MS,
		type CallStatusType,
		type SpeakerType,
		MessageKind
	} from '$lib/constants';
	import {
		ArrowRight,
		ChevronRight,
		Download,
		FileText,
		PhoneOff,
		CircleAlert,
		Send,
		Inbox,
		Phone,
		Check,
		Copy,
		User,
		Clock,
		MessageSquare,
		Headphones,
		SendHorizontal
	} from 'lucide-svelte';
	import { AudioListenStore } from '$lib/stores/audio-listen.svelte';
	import { Input } from '$lib/components/ui/input';

	let call: Call | null = $state(null);
	let assistant: Assistant | null = $state(null);
	let isLoading = $state(true);
	let error = $state('');
	let downloadError = $state('');
	let isLive = $state(false);
	let liveDurationSeconds = $state<number | null>(null);
	let liveCost = $state<number | null>(null);

	const locale = $derived(getLocale());

	const displayDuration = $derived.by(() => {
		if (isLive && liveDurationSeconds !== null) return formatDuration(liveDurationSeconds);
		return formatDuration(call?.duration ?? 0);
	});
	const displayCost = $derived.by(() => {
		if (isLive && liveCost !== null) return formatCostMinor(liveCost, call?.currency ?? 'RUB');
		if (call && typeof call.billed_cost === 'number') return callCostLabel(call.billed_cost, call.currency);
		return '—';
	});
	const displayCostLabel = $derived(m.calls_details_cost());
	let copiedNumber = $state<string | null>(null);
	let showConfigModal = $state(false);
	let selectedConfig = $state<Call['assistant_config'] | null>(null);
	let selectedConfigName = $state('');

	const configTimeline = $derived.by(() => {
		if (!call?.assistant_config) return [];
		const history = call.assistant_config_history;
		if (history?.length) return history;
		return [
			{
				assistant_id: call.assistant_id,
				name: call.assistant_config.name,
				config: call.assistant_config,
				at: call.started_at
			}
		];
	});
	const isTeamCall = $derived(configTimeline.length > 1);

	function openConfig(name: string | null | undefined, config: Call['assistant_config'] | null | undefined) {
		selectedConfigName = name || '—';
		selectedConfig = config ?? null;
		showConfigModal = true;
	}

	let audioListen: AudioListenStore | null = $state(null);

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

	const whisperAction = createResource(
		async () => {
			if (!call?.id || !pendingWhisperText.trim()) return;
			await sendWhisper({
				path: { call_id: call.id },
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

	let audioPlayerRef: ReturnType<typeof RecordingSection> | null = $state(null);
	let messageListRef: ReturnType<typeof MessageList> | null = $state(null);
	let audioCurrentTime = $state(0);
	let audioIsLoaded = $state(false);
	let audioActualDuration = $state(0);
	let activeMessageIndex = $state(-1);

	let liveTimerInterval: ReturnType<typeof setInterval> | null = null;
	let liveStartEpoch: number | null = null;

	function startLiveTimer() {
		stopLiveTimer();
		liveStartEpoch = call?.started_at ? parseUTCDate(call.started_at).getTime() : Date.now();
		liveDurationSeconds = 0;
		liveTimerInterval = setInterval(() => {
			liveDurationSeconds = Math.max(0, Math.floor((Date.now() - liveStartEpoch!) / 1000));
		}, LIVE_TIMER_INTERVAL_MS);
	}

	function stopLiveTimer() {
		if (liveTimerInterval) {
			clearInterval(liveTimerInterval);
			liveTimerInterval = null;
		}
		liveDurationSeconds = null;
		liveStartEpoch = null;
	}

	let leftColumnEl: HTMLElement | null = $state(null);
	let rightColumnEl: HTMLElement | null = $state(null);

	function syncColumnHeights() {
		if (!leftColumnEl || !rightColumnEl) return;
		rightColumnEl.style.height = 'auto';
		const leftHeight = leftColumnEl.getBoundingClientRect().height;
		if (leftHeight > 0) {
			rightColumnEl.style.height = `${leftHeight}px`;
		}
	}

	$effect(() => {
		if (!leftColumnEl) return;
		const observer = new ResizeObserver(syncColumnHeights);
		observer.observe(leftColumnEl);
		return () => observer.disconnect();
	});

	async function copyToClipboard(text: string) {
		if (!(await copyText(text))) {
			toast.error(m.errors_generic());
			return;
		}
		copiedNumber = text;
		setTimeout(() => {
			copiedNumber = null;
		}, COPY_FEEDBACK_DURATION_MS);
	}

	function formatMessageTime(dateString: string): string {
		return parseUTCDate(dateString).toLocaleTimeString(locale, {
			hour: '2-digit',
			minute: '2-digit',
			second: '2-digit'
		});
	}

	function setupLiveUpdates(callId: string): {
		cleanup: () => void;
		markReady: (initialCall: Call) => void;
		snapshotPromise: Promise<Call | null>;
	} {
		const unsubs: Array<() => void> = [];
		let ready = false;
		const pendingEvents: Array<{ type: string; event: unknown }> = [];

		let snapshotResolve: ((value: Call | null) => void) | null = null;
		const snapshotPromise = new Promise<Call | null>((resolve) => {
			snapshotResolve = resolve;
		});

		unsubs.push(
			liveWebSocket.on('call_snapshot', (event) => {
				if (event.call_id !== callId) return;
				const data = event.found && event.call ? (event.call as Call) : null;

				if (snapshotResolve) {
					snapshotResolve(data);
					snapshotResolve = null;
				} else if (data && ready) {
					call = data;
					if (data.status !== CallStatus.PROCESSING && data.status !== CallStatus.QUEUED) {
						isLive = false;
						stopLiveTimer();
						liveCost = null;
						audioListen?.disconnect();
					}
				}
			})
		);

		function appendTranscript(msg: {
			speaker: string;
			kind: string;
			message: string;
			audio_offset_ms?: number | null;
			replaces_open_turn?: boolean;
		}) {
			if (!call || !msg.speaker) return;
			const messages = call.messages || [];
			const last = messages[messages.length - 1];
			const content = msg.message || '';
			if (last?.speaker === msg.speaker && last.content === content) return;
			const replace = Boolean(msg.replaces_open_turn) && last?.speaker === msg.speaker;
			const newMessage: CallMessage = {
				speaker: msg.speaker as CallMessage['speaker'],
				kind: (msg.kind ?? MessageKind.SPEECH) as CallMessage['kind'],
				content,
				sequence: replace && last ? last.sequence : messages.length,
				created_at: new Date().toISOString(),
				audio_offset_ms: replace && last ? last.audio_offset_ms : (msg.audio_offset_ms ?? null)
			};
			call = { ...call, messages: replace ? [...messages.slice(0, -1), newMessage] : [...messages, newMessage] };
		}

		function handleEvent(type: string, evt: unknown) {
			if (type === 'call_started') {
				const e = evt as Extract<import('$lib/stores/websocket.svelte').WebSocketEvent, { type: 'call_started' }>;
				if (e.call_id === callId && call) {
					call = { ...call, status: CallStatus.PROCESSING as CallStatusType };
					isLive = true;
					startLiveTimer();
					if (!call.messages || call.messages.length === 0) {
						for (const m of e.data.messages || []) {
							appendTranscript(m);
						}
					}
				}
			} else if (type === 'transcript_update') {
				const e = evt as Extract<import('$lib/stores/websocket.svelte').WebSocketEvent, { type: 'transcript_update' }>;
				if (e.call_id === callId) {
					appendTranscript(e.message);
				}
			} else if (type === 'call_ended') {
				const e = evt as Extract<import('$lib/stores/websocket.svelte').WebSocketEvent, { type: 'call_ended' }>;
				if (e.call_id === callId && call) {
					call = {
						...call,
						status: (e.data.status || CallStatus.COMPLETED) as CallStatusType,
						duration: e.data.duration ?? call.duration,
						billed_cost: e.data.billed_cost ?? call.billed_cost,
						summary: e.data.summary ?? call.summary,
						sentiment: (e.data.sentiment as Call['sentiment']) ?? call.sentiment,
						sentiment_score: e.data.sentiment_score ?? call.sentiment_score,
						mood_curve: e.data.mood_curve ?? call.mood_curve,
						outcome: (e.data.outcome as Call['outcome']) ?? call.outcome,
						recording_peaks: e.data.recording_peaks ?? call.recording_peaks,
						recording_duration: e.data.recording_duration ?? call.recording_duration
					};
					isLive = false;
					stopLiveTimer();
					liveCost = null;
					audioListen?.disconnect();
					toast.success(m.calls_details_callended(), { id: `call-ended:${callId}` });

					getCall({ path: { call_id: callId }, throwOnError: true })
						.then((fresh) => {
							call = fresh;
						})
						.catch(() => {});
				}
			} else if (type === 'call_status_update') {
				const e = evt as Extract<import('$lib/stores/websocket.svelte').WebSocketEvent, { type: 'call_status_update' }>;
				if (e.call_id === callId && e.data.billed_cost !== undefined && e.data.billed_cost !== null) {
					liveCost = e.data.billed_cost;
				}
			}
		}

		function receive(type: string, evt: unknown) {
			if (ready) {
				handleEvent(type, evt);
			} else {
				pendingEvents.push({ type, event: evt });
			}
		}

		unsubs.push(
			liveWebSocket.on('call_started', (event) => {
				if (event.call_id === callId) receive('call_started', event);
			})
		);

		unsubs.push(
			liveWebSocket.on('transcript_update', (event) => {
				if (event.call_id === callId) receive('transcript_update', event);
			})
		);

		unsubs.push(
			liveWebSocket.on('call_status_update', (event) => {
				if (event.call_id === callId) receive('call_status_update', event);
			})
		);

		unsubs.push(
			liveWebSocket.on('call_ended', (event) => {
				if (event.call_id === callId) receive('call_ended', event);
			})
		);

		unsubs.push(
			liveWebSocket.on('reconnected', () => {
				liveWebSocket.send({ type: 'subscribe_call', call_id: callId });
			})
		);

		const cleanup = () => {
			unsubs.forEach((fn) => fn());
			stopLiveTimer();
			liveCost = null;
			audioListen?.disconnect();
			isLive = false;
		};

		const markReady = (initialCall: Call) => {
			call = initialCall;
			ready = true;
			for (const { type, event } of pendingEvents) {
				handleEvent(type, event);
			}
			pendingEvents.length = 0;
		};

		return { cleanup, markReady, snapshotPromise };
	}

	function getRelativeTime(dateString: string): string {
		return formatRelativeTime(dateString);
	}

	const hangupAction = createResource(
		async () => {
			if (!call?.id) return;
			await hangupCall({ path: { call_id: call.id }, throwOnError: true });
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtohangup()) }
	);

	const cancelAction = createResource(
		async () => {
			if (!call?.id) return;
			await cancelCall({ path: { call_id: call.id }, throwOnError: true });
			toast.success(m.toasts_callcancelled());
			call = await getCall({ path: { call_id: page.params.id ?? '' }, throwOnError: true });
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtocancelcall()) }
	);

	const downloadAction = createResource(
		async () => {
			if (!call) return;
			downloadError = '';
			const { url: presignedUrl } = await getCallRecording({
				path: { call_id: call.id },
				throwOnError: true
			});
			const recordingResponse = await fetch(presignedUrl);
			if (!recordingResponse.ok) throw new Error('Failed to download recording');
			const blob = await recordingResponse.blob();
			downloadBlob(blob, `call_${call.id}.mp3`);
			toast.success(m.toasts_recordingdownloaded());
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtodownload()), timeoutMs: null }
	);

	const downloadTranscriptAction = createResource(
		async () => {
			if (!call?.messages || !Array.isArray(call.messages) || call.messages.length === 0) return;

			const lines: string[] = [];
			lines.push(`${m.calls_details_transcript()}`);
			lines.push('='.repeat(50));
			lines.push('');
			lines.push(`${m.calls_details_callid()}: ${call.id}`);
			lines.push(`${m.calls_table_number()}: ${callCounterparty(call)}`);
			lines.push(`${m.calls_table_created()}: ${formatDate(call.created_at, 'long')}`);
			lines.push(`${m.calls_table_duration()}: ${formatDuration(call.duration)}`);
			lines.push('');
			lines.push('-'.repeat(50));
			lines.push('');

			const conversationMessages = call.messages.filter(isConversationMessage);
			for (const message of conversationMessages) {
				const speaker = speakerLabel(message.speaker);
				const timestamp = parseUTCDate(message.created_at).toLocaleTimeString(locale, {
					hour: '2-digit',
					minute: '2-digit',
					second: '2-digit'
				});
				lines.push(`[${timestamp}] ${speaker}:`);
				lines.push(message.content);
				lines.push('');
			}

			const transcriptText = lines.join('\n');
			const blob = new Blob([transcriptText], { type: 'text/plain;charset=utf-8' });
			downloadBlob(blob, `transcript-${call.id.slice(0, 8)}.txt`);
			toast.success(m.toasts_transcriptdownloaded());
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtodownload()) }
	);

	$effect(() => {
		if (hangupAction.error) toast.error(hangupAction.error);
	});
	$effect(() => {
		if (cancelAction.error) toast.error(cancelAction.error);
	});
	$effect(() => {
		if (downloadAction.error) downloadError = downloadAction.error;
	});
	$effect(() => {
		if (downloadTranscriptAction.error) toast.error(downloadTranscriptAction.error);
	});

	function handleHangup() {
		void hangupAction.run();
	}
	function handleCancel() {
		void cancelAction.run();
	}
	function handleDownloadRecording() {
		void downloadAction.run();
	}
	function handleDownloadTranscript() {
		void downloadTranscriptAction.run();
	}

	const isAudioSyncEnabled = $derived.by(() => {
		const c = call;
		return (
			c?.status === CallStatus.COMPLETED &&
			!!c.started_at &&
			!!c.recording_duration &&
			c.recording_duration > 0 &&
			audioIsLoaded
		);
	});

	const convMessages = $derived.by(() => {
		return call?.messages?.filter(isConversationMessage) ?? [];
	});

	const displayMessages = $derived.by(() => {
		if (!call?.messages) return [];
		return call.messages.filter(isDisplayableMessage);
	});

	const messageRows = $derived(buildTranscriptRows(displayMessages));

	const callerToConvIndex = $derived.by((): number[] => {
		const indices: number[] = [];
		for (let i = 0; i < convMessages.length; i++) {
			if (convMessages[i].speaker === Speaker.CALLER) indices.push(i);
		}
		return indices;
	});

	const isMoodSyncEnabled = $derived.by(() => {
		const c = call;
		return c?.status === CallStatus.COMPLETED && (c.mood_curve?.length ?? 0) > 0 && convMessages.length > 1;
	});

	const isSyncEnabled = $derived(isAudioSyncEnabled || isMoodSyncEnabled);

	const SPEAKER_LABEL = {
		caller: m.calls_details_customer,
		operator: m.calls_speaker_operator,
		assistant: m.calls_details_aiassistant
	};

	const speakerLabel = (speaker: SpeakerType): string => SPEAKER_LABEL[speakerRole(speaker)]();

	const hasOperatorTurns = $derived(convMessages.some((message) => message.speaker === Speaker.OPERATOR));

	const transcriptEndsAtSeconds = $derived.by((): number | null => {
		const c = call;
		const atMs = c?.transfer?.at_ms;
		return typeof atMs === 'number' ? atMs / 1000 : null;
	});

	const messageOffsets = $derived.by((): MessageOffset[] => {
		const c = call;
		if (!c?.started_at || !c.recording_duration || !c.messages) return [];
		return computeAllOffsets(c.messages.filter(isConversationMessage), c.started_at, c.ended_at, c.recording_duration);
	});

	$effect(() => {
		if (!isAudioSyncEnabled || messageOffsets.length === 0) {
			// Don't reset activeMessageIndex here — mood sync may be driving it.
			if (!isMoodSyncEnabled && activeMessageIndex !== -1) activeMessageIndex = -1;
			return;
		}
		const newIndex = findActiveMessageIndex(messageOffsets, audioCurrentTime);
		if (newIndex !== activeMessageIndex) activeMessageIndex = newIndex;
	});

	$effect(() => {
		if (activeMessageIndex < 0 || !messageListRef) return;
		if (messageListRef.getIsUserScrolledUp()) return;
		messageListRef.scrollToIndex(activeMessageIndex);
	});

	function handleMessageClick(index: number) {
		if (isAudioSyncEnabled && audioPlayerRef && messageOffsets[index]) {
			audioPlayerRef.seekTo(messageOffsets[index].offsetSeconds);
		} else if (isMoodSyncEnabled) {
			activeMessageIndex = index;
		}
	}

	let momentCued = false;
	$effect(() => {
		if (momentCued || !isSyncEnabled) return;
		const raw = page.url.searchParams.get(CALL_MOMENT_PARAM);
		if (raw === null) return;
		if (call?.recording_duration && !isAudioSyncEnabled) return;
		momentCued = true;
		const turns = (call?.messages ?? []).filter(isConversationMessage);
		const idx = findMessageIndexByOffset(turns, Number(raw));
		if (idx >= 0) handleMessageClick(idx);
	});

	const effectiveDuration = $derived.by(() => {
		const serverDuration = call?.recording_duration ?? 0;
		if (serverDuration > 0) return serverDuration;
		return Number.isFinite(audioActualDuration) && audioActualDuration > 0 ? audioActualDuration : 0;
	});

	const moodProgress = $derived.by(() => {
		if (isAudioSyncEnabled && effectiveDuration > 0) {
			return audioCurrentTime / effectiveDuration;
		}
		if (isMoodSyncEnabled && activeMessageIndex >= 0 && convMessages.length > 1) {
			return activeMessageIndex / (convMessages.length - 1);
		}
		return -1;
	});

	function handleMoodSeek(fraction: number) {
		if (isAudioSyncEnabled && audioPlayerRef && effectiveDuration > 0) {
			audioPlayerRef.seekTo(fraction * effectiveDuration);
		} else if (isMoodSyncEnabled) {
			const targetIndex = Math.round(fraction * (convMessages.length - 1));
			activeMessageIndex = targetIndex;
			messageListRef?.scrollToIndex(targetIndex);
		}
	}

	const moodSyncData = $derived.by((): { points: MoodPoint[]; fractions: number[] } | undefined => {
		const c = call;
		if (!c?.mood_curve || c.mood_curve.length === 0) return undefined;

		if (isAudioSyncEnabled && messageOffsets.length > 0) {
			const dur = effectiveDuration > 0 ? effectiveDuration : c.recording_duration!;
			return buildMoodSyncData(c.mood_curve, (p) => {
				const convIdx = callerToConvIndex[p.caller_turn_index] ?? 0;
				const offset = messageOffsets[convIdx];
				return offset ? Math.min(offset.offsetSeconds / dur, 1) : 0;
			});
		}

		if (isMoodSyncEnabled && convMessages.length > 1) {
			const maxIdx = convMessages.length - 1;
			return buildMoodSyncData(c.mood_curve, (p) => {
				const convIdx = callerToConvIndex[p.caller_turn_index] ?? 0;
				return Math.min(convIdx / maxIdx, 1);
			});
		}

		return undefined;
	});

	$effect(() => {
		const assistantId = call?.assistant_id;
		if (!assistantId || assistant?.id === assistantId) return;
		let cancelled = false;
		(async () => {
			try {
				const fetched = await getAssistant({ path: { assistant_id: assistantId }, throwOnError: true });
				if (!cancelled) assistant = fetched;
			} catch {
				// Deleted or inaccessible — leave ``assistant`` null.
			}
		})();
		return () => {
			cancelled = true;
		};
	});

	$effect(() => {
		let live: ReturnType<typeof setupLiveUpdates> | undefined;
		const callId = page.params.id ?? '';
		(async () => {
			// 1. Register WS handlers (including call_snapshot) BEFORE requesting data.
			//    Events arriving while we wait are buffered and replayed by markReady().
			live = setupLiveUpdates(callId);

			// 2. Prefer WS snapshot (same channel as subsequent events — no race).
			//    Fall back to REST if WS is disconnected, send fails, or snapshot times out.
			let initialCall: Call | null = null;
			const SNAPSHOT_TIMEOUT_MS = 3000;

			const sent = liveWebSocket.send({ type: 'subscribe_call', call_id: callId });
			if (sent) {
				initialCall = await Promise.race([
					live.snapshotPromise,
					new Promise<null>((resolve) => setTimeout(() => resolve(null), SNAPSHOT_TIMEOUT_MS))
				]);
			}

			if (!initialCall) {
				try {
					initialCall = await getCall({ path: { call_id: callId }, throwOnError: true });
				} catch (err) {
					error = getErrorMessage(err, m.errors_failedtoloadcall());
					isLoading = false;
					return;
				}
			}

			isLoading = false;

			// 3. Merge initial data with any buffered WebSocket events.
			live.markReady(initialCall);

			if (call && (call.status === CallStatus.PROCESSING || call.status === CallStatus.QUEUED)) {
				if (call.status === CallStatus.PROCESSING && !isLive) {
					isLive = true;
					startLiveTimer();
				}
			} else {
				// Call is not live — tear down unneeded listeners.
				live.cleanup();
				live = undefined;
			}
		})();

		return () => {
			live?.cleanup();
		};
	});
</script>

<DashboardPageMeta title={m.calls_call_title()} />

<div class="space-y-6">
	<PageHeader backHref="/dashboard/calls" title={m.calls_calldetails()} description={m.calls_details_callinformation()}>
		{#snippet actions()}
			{#if call?.status === CallStatus.COMPLETED}
				<Button variant="outline" onclick={handleDownloadRecording} disabled={downloadAction.isLoading}>
					{#if downloadAction.isLoading}
						<div class="mr-2 h-4 w-4 animate-spin rounded-full border-2 border-current border-t-transparent"></div>
					{:else}
						<Download class="mr-2 h-4 w-4" />
					{/if}
					{m.calls_details_downloadaudio()}
				</Button>
			{/if}
			{#if call?.status !== CallStatus.PROCESSING && call?.messages && Array.isArray(call.messages) && call.messages.length > 0}
				<Button variant="outline" onclick={handleDownloadTranscript} disabled={downloadTranscriptAction.isLoading}>
					{#if downloadTranscriptAction.isLoading}
						<div class="mr-2 h-4 w-4 animate-spin rounded-full border-2 border-current border-t-transparent"></div>
					{:else}
						<FileText class="mr-2 h-4 w-4" />
					{/if}
					{m.calls_details_downloadtranscript()}
				</Button>
			{/if}
			{#if call?.status === CallStatus.PROCESSING}
				<Button
					variant={audioListen?.isListening ? 'default' : 'outline'}
					onclick={() => {
						if (!audioListen) audioListen = new AudioListenStore();
						if (audioListen.isListening) {
							audioListen.disconnect();
						} else if (call) {
							audioListen.connect(call.id);
						}
					}}
				>
					<Headphones class="mr-2 h-4 w-4 {audioListen?.isListening ? 'animate-pulse' : ''}" />
					{audioListen?.isListening ? m.calls_details_stoplistening() : m.calls_details_listen()}
				</Button>
				<Button variant="destructive" onclick={handleHangup} disabled={hangupAction.isLoading}>
					{#if hangupAction.isLoading}
						<Spinner size="sm" class="mr-2" />
						{m.calls_details_hangingup()}
					{:else}
						<PhoneOff class="mr-2 h-4 w-4" />
						{m.calls_details_hangup()}
					{/if}
				</Button>
			{/if}
			{#if call?.status === CallStatus.SCHEDULED || call?.status === CallStatus.QUEUED}
				<Button variant="destructive" onclick={handleCancel} disabled={cancelAction.isLoading}>
					{#if cancelAction.isLoading}
						<Spinner size="sm" class="mr-2" />
						{m.calls_details_cancelling()}
					{:else}
						<PhoneOff class="mr-2 h-4 w-4" />
						{m.calls_details_cancelcall()}
					{/if}
				</Button>
			{/if}
		{/snippet}
	</PageHeader>

	{#if error}
		<Alert variant="error">{error}</Alert>
	{/if}

	{#if call?.error}
		<Alert variant="warning">
			<div class="flex items-center gap-2">
				<CircleAlert class="h-4 w-4 shrink-0" />
				<span>{m.calls_detail_calderror({ error: call.error })}</span>
			</div>
		</Alert>
	{/if}

	{#if downloadError}
		<Alert variant="warning">
			<div class="flex items-center gap-2">
				<CircleAlert class="h-4 w-4" />
				{downloadError}
			</div>
		</Alert>
	{/if}

	{#if isLoading}
		<div class="grid gap-6 @4xl:grid-cols-2">
			<Card>
				<CardHeader class="pb-4">
					<div class="flex items-start justify-between">
						<div class="flex items-center gap-3">
							<div class="skeleton-shimmer h-10 w-10 rounded-xl"></div>
							<div>
								<div class="skeleton-shimmer mb-2 h-5 w-32 rounded-sm"></div>
								<div class="skeleton-shimmer h-4 w-24 rounded-sm"></div>
							</div>
						</div>
						<div class="skeleton-shimmer h-6 w-20 rounded-full"></div>
					</div>
				</CardHeader>
				<CardContent class="space-y-5">
					<div class="skeleton-shimmer h-24 rounded-lg"></div>
					<div class="grid grid-cols-3 gap-4">
						{#each Array.from({ length: 3 }) as _, i (i)}
							<div class="skeleton-shimmer h-20 rounded-lg"></div>
						{/each}
					</div>
					<div class="space-y-3">
						{#each Array.from({ length: 2 }) as _, i (i)}
							<div class="skeleton-shimmer h-8 rounded-sm"></div>
						{/each}
					</div>
				</CardContent>
			</Card>
			<Card>
				<CardHeader>
					<div class="skeleton-shimmer mb-2 h-6 w-32 rounded-sm"></div>
					<div class="skeleton-shimmer h-4 w-24 rounded-sm"></div>
				</CardHeader>
				<CardContent>
					<div class="space-y-3">
						{#each Array.from({ length: 5 }) as _, i (i)}
							<div class="flex gap-2">
								<div class="skeleton-shimmer h-7 w-7 rounded-full"></div>
								<div class="skeleton-shimmer h-16 flex-1 rounded-2xl"></div>
							</div>
						{/each}
					</div>
				</CardContent>
			</Card>
		</div>
	{:else if call}
		<div class="grid gap-6 @4xl:grid-cols-2">
			<div bind:this={leftColumnEl} class="self-start">
				<Card>
					<CardHeader class="pb-4">
						<div class="flex items-start justify-between">
							<div class="flex items-center gap-3">
								<div
									class="flex h-10 w-10 items-center justify-center rounded-xl {call.direction ===
									CallDirection.OUTGOING
										? 'bg-success-muted'
										: 'bg-info-muted'}"
								>
									{#if call.direction === CallDirection.OUTGOING}
										<Send class="text-success-700 h-5 w-5" />
									{:else}
										<Inbox class="text-info-700 h-5 w-5" />
									{/if}
								</div>
								<div>
									<CardTitle class="text-lg"
										>{call.direction === CallDirection.OUTGOING
											? m.calls_direction_outgoingcall()
											: m.calls_direction_incomingcall()}</CardTitle
									>
									<CardDescription>{getRelativeTime(call.created_at)}</CardDescription>
								</div>
							</div>
							<StatusBadge kind="call" status={call.status} />
						</div>
					</CardHeader>
					<CardContent class="space-y-5">
						<div class="bg-muted/50 rounded-xl p-4">
							<div class="mb-3 flex items-center gap-2">
								<Phone class="text-muted-foreground h-4 w-4" />
								<span class="text-muted-foreground text-sm font-medium">{m.calls_details_contact()}</span>
							</div>
							<div class="space-y-2">
								<div class="flex items-center justify-between">
									<span class="text-muted-foreground text-sm"
										>{call.direction === CallDirection.OUTGOING
											? m.calls_details_called()
											: m.calls_details_caller()}</span
									>
									<div class="flex items-center gap-2">
										<span class="font-mono font-medium">{callCounterparty(call)}</span>
										<button
											type="button"
											class="text-muted-foreground hover:text-foreground cursor-pointer rounded-sm p-1 transition-colors"
											onclick={() => call && copyToClipboard(callCounterparty(call))}
											title={m.common_copy()}
										>
											{#if copiedNumber === callCounterparty(call)}
												<Check class="text-success-700 h-3.5 w-3.5" />
											{:else}
												<Copy class="h-3.5 w-3.5" />
											{/if}
										</button>
									</div>
								</div>
								{#if callOwnNumber(call)}
									<div class="flex items-center justify-between">
										<span class="text-muted-foreground text-sm"
											>{call.direction === CallDirection.OUTGOING ? m.common_from() : m.common_to()}</span
										>
										<div class="flex items-center gap-2">
											<span class="text-muted-foreground font-mono">{callOwnNumber(call)}</span>
											<button
												type="button"
												class="text-muted-foreground hover:text-foreground cursor-pointer rounded-sm p-1 transition-colors"
												onclick={() => call && copyToClipboard(callOwnNumber(call) || '')}
												title={m.common_copy()}
											>
												{#if copiedNumber === callOwnNumber(call)}
													<Check class="text-success-700 h-3.5 w-3.5" />
												{:else}
													<Copy class="h-3.5 w-3.5" />
												{/if}
											</button>
										</div>
									</div>
								{/if}
							</div>
						</div>

						{#if call.assistant_config}
							<div class="bg-muted/50 rounded-xl p-4">
								<div class="mb-3 flex items-center justify-between">
									<div class="flex items-center gap-2">
										<User class="text-muted-foreground h-4 w-4" />
										<span class="text-muted-foreground text-sm font-medium">
											{isTeamCall ? m.calls_details_participants() : m.calls_details_assistantconfig()}
										</span>
									</div>
									{#if call?.assistant_id && !isTeamCall}
										<a
											href="/dashboard/assistants/{call.assistant_id}"
											class="text-muted-foreground hover:text-primary inline-flex items-center gap-1 text-xs transition-colors"
										>
											{m.calls_details_viewcurrentconfig()}
											<ArrowRight class="h-3 w-3" />
										</a>
									{/if}
								</div>
								{#if isTeamCall}
									<div class="space-y-1">
										{#each configTimeline as segment, i (segment.assistant_id ?? segment.at ?? i)}
											<button
												type="button"
												class="hover:bg-muted -mx-2 flex w-[calc(100%+1rem)] items-center gap-3 rounded-md p-2 text-left transition-colors"
												onclick={() => openConfig(segment.name, segment.config)}
											>
												<Avatar id={segment.assistant_id || String(i)} name={segment.name || '?'} size="md" />
												<div class="min-w-0 flex-1">
													<div class="truncate font-medium">{segment.name || '—'}</div>
													<div class="text-muted-foreground text-xs">
														{i === 0 ? m.calls_details_entry() : m.calls_details_handoff()}
														{#if segment.at}
															· {formatMessageTime(segment.at)}
														{/if}
													</div>
													{#if segment.reason}
														<div class="text-muted-foreground/80 mt-0.5 text-xs italic">
															{segment.reason}{#if segment.confidence !== null && segment.confidence !== undefined}
																&nbsp;· {Math.round(segment.confidence * 100)}%
															{/if}
														</div>
													{/if}
												</div>
												<ChevronRight class="text-muted-foreground h-4 w-4 shrink-0" />
											</button>
										{/each}
									</div>
								{:else}
									{@const entryConfig = call.assistant_config}
									<button
										type="button"
										class="hover:bg-muted -mx-2 flex w-[calc(100%+1rem)] items-center gap-3 rounded-md p-2 text-left transition-colors"
										onclick={() => openConfig(entryConfig.name, entryConfig)}
									>
										{#if assistant}
											<Avatar id={assistant.id} name={assistant.name} avatarUrl={assistant.avatar_url} size="md" />
										{:else if call.assistant_id}
											<Avatar id={call.assistant_id} name={call.assistant_config.name} size="md" />
										{/if}
										<div class="min-w-0 flex-1">
											<div class="font-medium">{call.assistant_config.name}</div>
											<div class="text-muted-foreground text-xs">
												{m.calls_details_atcalltime()}
											</div>
										</div>
										<ChevronRight class="text-muted-foreground h-4 w-4 shrink-0" />
									</button>
								{/if}
							</div>
						{/if}

						<div class="grid grid-cols-1 gap-3 @xl:grid-cols-3 @xl:gap-4">
							<div class="bg-muted/30 rounded-xl p-3 text-center">
								<div class="text-foreground text-2xl font-bold tabular-nums">{displayDuration}</div>
								<div class="text-muted-foreground mt-0.5 text-xs">{m.calls_details_duration()}</div>
							</div>
							<div class="bg-muted/30 rounded-xl p-3 text-center">
								<div class="text-foreground text-2xl font-bold tabular-nums">{displayCost}</div>
								<div class="text-muted-foreground mt-0.5 text-xs">{displayCostLabel}</div>
							</div>
							<div class="bg-muted/30 rounded-xl p-3 text-center">
								<div class="text-foreground text-2xl font-bold tabular-nums">
									{#if call.latency}
										{formatLatency(call.latency.median_ms)}
									{:else}
										—
									{/if}
								</div>
								<div class="text-muted-foreground mt-0.5 text-xs">{m.calls_details_latency()}</div>
							</div>
						</div>

						<div class="space-y-3">
							<div class="flex items-center gap-2">
								<Clock class="text-muted-foreground h-4 w-4" />
								<span class="text-muted-foreground text-sm font-medium">{m.calls_details_timeline()}</span>
							</div>
							<div class="flex items-center gap-3 text-sm">
								<div class="bg-muted-foreground flex h-2 w-2 rounded-full"></div>
								<span class="text-muted-foreground">{m.calls_details_created()}</span>
								<span class="ml-auto font-medium">{formatDate(call.created_at, 'long')}</span>
							</div>
							{#if call.scheduled_at}
								<div class="flex items-center gap-3 text-sm">
									<div class="bg-warning flex h-2 w-2 rounded-full"></div>
									<span class="text-muted-foreground">{m.calls_details_scheduled()}</span>
									<span class="ml-auto font-medium">{formatDate(call.scheduled_at, 'long')}</span>
								</div>
							{/if}
							{#if call.started_at}
								<div class="flex items-center gap-3 text-sm">
									<div class="bg-success flex h-2 w-2 rounded-full"></div>
									<span class="text-muted-foreground">{m.calls_details_started()}</span>
									<span class="ml-auto font-medium">{formatDate(call.started_at, 'long')}</span>
								</div>
							{/if}
							{#if call.ended_at}
								<div class="flex items-center gap-3 text-sm">
									<div
										class="flex h-2 w-2 rounded-full {call.status === CallStatus.COMPLETED
											? 'bg-success'
											: call.status === CallStatus.ERROR
												? 'bg-destructive'
												: 'bg-warning'}"
									></div>
									<span class="text-muted-foreground">{m.calls_details_ended()}</span>
									<span class="ml-auto font-medium">{formatDate(call.ended_at, 'long')}</span>
								</div>
							{/if}
							{#if call.end_call_reason}
								<div class="flex items-center gap-3 text-sm">
									<div class="bg-muted flex h-2 w-2 rounded-full"></div>
									<span class="text-muted-foreground">{m.calls_details_endreason()}</span>
									<span class="ml-auto font-medium">{callEndReasonLabel(call.end_call_reason)}</span>
								</div>
							{/if}
						</div>

						{#if call.call_sid}
							<div class="border-t pt-3">
								<div class="flex items-center justify-between text-sm">
									<span class="text-muted-foreground">{m.calls_details_callsid()}</span>
									<code class="bg-muted rounded-sm px-2 py-1 font-mono text-xs">{call.call_sid}</code>
								</div>
							</div>
						{/if}

						{#if call.summary}
							<SummarySection summary={call.summary} class="border-t pt-4" />
						{/if}

						{#if call.sentiment || (call.mood_curve && call.mood_curve.length >= 2)}
							<MoodSection
								points={isSyncEnabled && moodSyncData ? moodSyncData.points : (call.mood_curve ?? [])}
								sentiment={call.sentiment}
								sentimentScore={call.sentiment_score}
								progress={isSyncEnabled ? moodProgress : -1}
								timeFractions={isSyncEnabled && moodSyncData ? moodSyncData.fractions : undefined}
								onseek={isSyncEnabled ? handleMoodSeek : undefined}
								class="border-t pt-4"
							/>
						{/if}

						{#if call.status === CallStatus.COMPLETED}
							<RecordingSection
								bind:this={audioPlayerRef}
								bind:currentTime={audioCurrentTime}
								bind:isLoaded={audioIsLoaded}
								bind:audioDuration={audioActualDuration}
								callId={call.id}
								peaks={call.recording_peaks}
								recordingDuration={call.recording_duration}
								recordingEnabled={call.assistant_config?.recording_enabled ?? true}
								class="border-t pt-4"
							>
								{#snippet action()}
									{#if call?.assistant_id && !isTeamCall}
										<a
											href="/dashboard/assistants/{call?.assistant_id}"
											class="text-muted-foreground hover:text-primary mt-3 inline-flex items-center gap-1 text-xs transition-colors"
										>
											{m.calls_details_recordingenable()}
											<ArrowRight class="h-3 w-3" />
										</a>
									{/if}
								{/snippet}
							</RecordingSection>
						{/if}
					</CardContent>
				</Card>
			</div>

			<div bind:this={rightColumnEl} class="flex flex-col overflow-hidden">
				<Card class="flex h-full flex-col overflow-hidden">
					<CardHeader>
						<div class="flex flex-wrap items-center justify-between gap-2">
							<CardTitle class="text-lg">{m.calls_details_conversation()}</CardTitle>

							{#if call.messages && Array.isArray(call.messages) && call.messages.length > 0}
								<div class="text-muted-foreground flex items-center gap-3 text-xs">
									<div class="flex items-center gap-1.5">
										<div class="bg-primary h-3 w-3 rounded-full"></div>
										<span>{m.calls_details_customer()}</span>
									</div>
									<div class="flex items-center gap-1.5">
										<div class="bg-muted border-border h-3 w-3 rounded-full border"></div>
										<span>{m.calls_details_aiassistant()}</span>
									</div>
									{#if hasOperatorTurns}
										<div class="flex items-center gap-1.5">
											<div class="bg-accent ring-border/60 h-3 w-3 rounded-full ring-1"></div>
											<span>{m.calls_speaker_operator()}</span>
										</div>
									{/if}
								</div>
							{/if}
						</div>
					</CardHeader>
					<CardContent class="flex min-h-0 flex-1 flex-col overflow-hidden">
						{#if call.messages && Array.isArray(call.messages) && call.messages.length > 0}
							<MessageList bind:this={messageListRef} messages={displayMessages} class="flex-1">
								<div class="space-y-2 px-2 py-1">
									{#each messageRows as row (row.key)}
										{#if row.kind === 'whisper'}
											<div
												class="border-muted/50 text-muted-foreground flex items-center justify-center gap-1.5 border-b border-dashed py-1.5 text-xs"
											>
												<span class="font-semibold tracking-wide uppercase">{m.whisper_label()}</span>
												<span>{row.whisperText}</span>
											</div>
										{:else if row.kind === 'handover'}
											{@const handoverAt =
												isAudioSyncEnabled && typeof transcriptEndsAtSeconds === 'number'
													? transcriptEndsAtSeconds
													: null}
											<HandoverDivider
												variant={row.variant}
												target={row.target}
												note={row.variant === 'failed'
													? m.calls_handover_failed_note()
													: row.variant === 'teammate'
														? m.calls_handover_teammate_note()
														: m.calls_handover_transcribed()}
												onseek={handoverAt !== null && row.variant === 'human'
													? () => audioPlayerRef?.seekTo(handoverAt)
													: undefined}
											/>
										{:else}
											<div data-message-index={row.convIndex}>
												<ChatBubble
													content={row.content}
													role={speakerRole(row.speaker)}
													isFirstInGroup={row.isFirstInGroup}
													isLastInGroup={row.isLastInGroup}
													timestamp={formatMessageTime(row.createdAt)}
													active={isSyncEnabled && activeMessageIndex === row.convIndex}
													onclick={isSyncEnabled ? () => handleMessageClick(row.convIndex) : undefined}
													class={row.isFirstInGroup && row.index !== 0 ? 'mt-4' : ''}
												/>
											</div>
										{/if}
									{/each}
								</div>
							</MessageList>

							{#if isLive}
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
						{:else}
							<SectionEmpty
								icon={MessageSquare}
								title={m.calls_details_nomessages()}
								description={call.status === CallStatus.ERROR
									? m.calls_details_callfaileddescription()
									: call.status === CallStatus.PROCESSING
										? m.calls_details_callinprogressdescription()
										: m.calls_details_nomessagesdescription()}
							/>
						{/if}
					</CardContent>
				</Card>
			</div>
		</div>
	{/if}
</div>

{#if selectedConfig}
	<Dialog
		bind:open={showConfigModal}
		title={selectedConfigName}
		description={m.calls_details_assistantconfigdescription()}
		class="max-w-2xl"
	>
		<div class="max-h-[60vh] overflow-auto">
			<pre class="bg-muted text-foreground overflow-x-auto rounded-lg p-4 text-sm">{JSON.stringify(
					selectedConfig,
					null,
					2
				)}</pre>
		</div>
	</Dialog>
{/if}
