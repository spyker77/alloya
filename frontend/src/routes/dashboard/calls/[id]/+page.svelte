<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';
	import { callEndReasonLabel, callStatusLabel } from '$lib/i18n/lookups-dashboard';
	import { getLocale } from '$lib/i18n/runtime';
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
	import { Badge } from '$lib/components/ui/badge';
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
	import {
		downloadBlob,
		getErrorMessage,
		formatDate,
		formatDuration,
		formatLatency,
		formatRelativeTime,
		parseUTCDate,
		isConversationMessage,
		isWhisperMessage,
		getWhisperText,
		transcriptAction,
		computeAllOffsets,
		findActiveMessageIndex,
		buildMoodSyncData,
		formatCostMinor,
		type MessageOffset
	} from '$lib/utils';
	import {
		getStatusBadgeVariant,
		Speaker,
		type SpeakerType,
		CallStatus,
		CallDirection,
		COPY_FEEDBACK_DURATION_MS,
		LIVE_TIMER_INTERVAL_MS,
		type CallStatusType
	} from '$lib/constants';
	import {
		ChevronRight,
		Download,
		FileText,
		PhoneOff,
		CircleX,
		CircleAlert,
		Send,
		Inbox,
		Phone,
		Check,
		Copy,
		User,
		ExternalLink,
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

	// Derived display values — single source of truth to prevent race-condition duplicates
	// during the live→completed transition.
	const displayDuration = $derived.by(() => {
		if (isLive && liveDurationSeconds !== null) return formatDuration(liveDurationSeconds);
		return formatDuration(call?.duration ?? 0);
	});
	const displayCost = $derived.by(() => {
		if (isLive && liveCost !== null) return formatCostMinor(liveCost, call?.currency ?? 'RUB');
		if (call && call.billed_cost) return formatCostMinor(call.billed_cost, call.currency);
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

	// Live audio listening
	let audioListen: AudioListenStore | null = $state(null);

	// Whisper state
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

	// Audio ↔ Transcript sync
	let audioPlayerRef: ReturnType<typeof RecordingSection> | null = $state(null);
	let messageListRef: ReturnType<typeof MessageList> | null = $state(null);
	let audioCurrentTime = $state(0);
	let audioIsLoaded = $state(false);
	let audioActualDuration = $state(0);
	let activeMessageIndex = $state(-1);

	// Live duration timer — managed imperatively by setupLiveUpdates/cleanupLiveUpdates.
	let liveTimerInterval: ReturnType<typeof setInterval> | null = null;
	let liveStartEpoch: number | null = null;

	function startLiveTimer() {
		stopLiveTimer();
		// Use call.started_at if available, otherwise approximate with Date.now().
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

	// Column height sync (left column determines right column height)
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
		try {
			await navigator.clipboard.writeText(text);
			copiedNumber = text;
			toast.success(m.toasts_copied());
			setTimeout(() => {
				copiedNumber = null;
			}, COPY_FEEDBACK_DURATION_MS);
		} catch {
			console.error('Failed to copy');
		}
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

		// Promise that resolves when the first call_snapshot for this call arrives.
		// Subsequent snapshots (e.g. after reconnect) update `call` directly.
		let snapshotResolve: ((value: Call | null) => void) | null = null;
		const snapshotPromise = new Promise<Call | null>((resolve) => {
			snapshotResolve = resolve;
		});

		unsubs.push(
			liveWebSocket.on('call_snapshot', (event) => {
				if (event.call_id !== callId) return;
				const data = event.found && event.call ? (event.call as Call) : null;

				if (snapshotResolve) {
					// Initial load — resolve the promise so markReady() can proceed.
					snapshotResolve(data);
					snapshotResolve = null;
				} else if (data && ready) {
					// Subsequent snapshot (e.g. after reconnect) — update call directly.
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

		function appendTranscript(msg: { speaker: string; message: string; audio_offset_ms?: number | null }) {
			if (!call || !msg.speaker) return;
			const messages = call.messages || [];
			const last = messages[messages.length - 1];
			const content = msg.message || '';
			const action = transcriptAction(last?.speaker, last?.content, msg.speaker, content);
			if (action === 'skip') return;
			const replace = action === 'replace';
			const newMessage: CallMessage = {
				speaker: msg.speaker as CallMessage['speaker'],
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
					// Only merge accumulated messages if snapshot hasn't already provided them.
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

					// Re-fetch from REST for the authoritative final state.
					// The WS event lacks ended_at, messages with audio_offset_ms, etc.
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

		// call_started — handles queued→processing transition via WebSocket.
		unsubs.push(
			liveWebSocket.on('call_started', (event) => {
				if (event.call_id === callId) receive('call_started', event);
			})
		);

		// Transcript updates for this call
		unsubs.push(
			liveWebSocket.on('transcript_update', (event) => {
				if (event.call_id === callId) receive('transcript_update', event);
			})
		);

		// Live cost updates
		unsubs.push(
			liveWebSocket.on('call_status_update', (event) => {
				if (event.call_id === callId) receive('call_status_update', event);
			})
		);

		// Call ended — enriched payload includes all analysis data.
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
			// Replay buffered events that arrived while loading.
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

	function getTranslatedStatus(status: string): string {
		return callStatusLabel(status);
	}

	const hangupAction = createResource(
		async () => {
			if (!call?.id) return;
			await hangupCall({ path: { call_id: call.id }, throwOnError: true });
			// No toast — the call_ended WebSocket event delivers analysis data and shows the toast.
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
		{ onError: (err) => getErrorMessage(err, m.errors_failedtodownload()) }
	);

	const downloadTranscriptAction = createResource(
		async () => {
			if (!call?.messages || !Array.isArray(call.messages) || call.messages.length === 0) return;

			const lines: string[] = [];
			lines.push(`${m.calls_details_transcript()}`);
			lines.push('='.repeat(50));
			lines.push('');
			lines.push(`${m.calls_details_callid()}: ${call.id}`);
			lines.push(`${m.calls_table_number()}: ${call.called_number}`);
			lines.push(`${m.calls_table_created()}: ${formatDate(call.created_at, 'long')}`);
			lines.push(`${m.calls_table_duration()}: ${formatDuration(call.duration)}`);
			lines.push('');
			lines.push('-'.repeat(50));
			lines.push('');

			const conversationMessages = call.messages.filter(isConversationMessage);
			for (const message of conversationMessages) {
				const speaker = message.speaker === Speaker.CALLER ? m.calls_details_customer() : m.calls_details_aiassistant();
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
	// downloadAction error goes to local downloadError (Alert pattern, like list-load failures).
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
		return call.messages.filter((msg) => isConversationMessage(msg) || isWhisperMessage(msg));
	});

	// Memoized transcript rows + group metadata in two linear passes — recomputes only when messages change,
	// not on every render (was O(n²) {@const} per render: indexOf + slice().filter() per message).
	type MessageRow =
		| { kind: 'whisper'; key: number; whisperText: string }
		| {
				kind: 'message';
				key: number;
				index: number;
				content: string;
				speaker: SpeakerType;
				createdAt: string;
				convIndex: number;
				isFirstInGroup: boolean;
				isLastInGroup: boolean;
		  };
	const messageRows = $derived.by((): MessageRow[] => {
		const rows: MessageRow[] = displayMessages.map((msg, index) =>
			isWhisperMessage(msg)
				? { kind: 'whisper', key: msg.sequence, whisperText: getWhisperText(msg) }
				: {
						kind: 'message',
						key: msg.sequence,
						index,
						content: msg.content,
						speaker: msg.speaker as SpeakerType,
						createdAt: msg.created_at,
						convIndex: -1,
						isFirstInGroup: false,
						isLastInGroup: false
					}
		);
		let convIndex = -1;
		let prevSpeaker: SpeakerType | null = null;
		for (const row of rows) {
			if (row.kind !== 'message') continue;
			row.convIndex = ++convIndex;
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

	const messageOffsets = $derived.by((): MessageOffset[] => {
		const c = call;
		if (!c?.started_at || !c.recording_duration || !c.messages) return [];
		return computeAllOffsets(c.messages.filter(isConversationMessage), c.started_at, c.ended_at, c.recording_duration);
	});

	// Update active message from audio playback time
	$effect(() => {
		if (!isAudioSyncEnabled || messageOffsets.length === 0) {
			// Don't reset activeMessageIndex here — mood sync may be driving it.
			if (!isMoodSyncEnabled && activeMessageIndex !== -1) activeMessageIndex = -1;
			return;
		}
		const newIndex = findActiveMessageIndex(messageOffsets, audioCurrentTime);
		if (newIndex !== activeMessageIndex) activeMessageIndex = newIndex;
	});

	// Auto-scroll transcript to active message (only when user hasn't scrolled up)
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

	// --- Audio ↔ Mood curve sync ---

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

		// Audio-time fractions (when recording exists).
		if (isAudioSyncEnabled && messageOffsets.length > 0) {
			const dur = effectiveDuration > 0 ? effectiveDuration : c.recording_duration!;
			return buildMoodSyncData(c.mood_curve, (p) => {
				const convIdx = callerToConvIndex[p.caller_turn_index] ?? 0;
				const offset = messageOffsets[convIdx];
				return offset ? Math.min(offset.offsetSeconds / dur, 1) : 0;
			});
		}

		// Index-based fractions (no recording).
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
						<CircleX class="mr-2 h-4 w-4" />
						{m.calls_details_cancelcall()}
					{/if}
				</Button>
			{/if}
		{/snippet}
	</PageHeader>

	{#if error}
		<Alert variant="error">{error}</Alert>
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
		<!-- Skeleton Loading State -->
		<div class="grid gap-6 lg:grid-cols-2">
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
		<div class="grid gap-6 lg:grid-cols-2">
			<!-- Call Info (self-start prevents grid stretch so we can measure intrinsic height) -->
			<div bind:this={leftColumnEl} class="self-start">
				<Card>
					<CardHeader class="pb-4">
						<div class="flex items-start justify-between">
							<div class="flex items-center gap-3">
								<!-- Direction icon -->
								<div
									class="flex h-10 w-10 items-center justify-center rounded-xl {call.direction ===
									CallDirection.OUTGOING
										? 'bg-success-muted'
										: 'bg-info-muted'}"
								>
									{#if call.direction === CallDirection.OUTGOING}
										<Send class="text-success h-5 w-5" />
									{:else}
										<Inbox class="text-info h-5 w-5" />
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
							<Badge variant={getStatusBadgeVariant(call.status)} class="capitalize"
								>{getTranslatedStatus(call.status)}</Badge
							>
						</div>
					</CardHeader>
					<CardContent class="space-y-5">
						<!-- Phone Numbers -->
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
										<span class="font-mono font-medium">{call.called_number}</span>
										<button
											type="button"
											class="text-muted-foreground hover:text-foreground cursor-pointer rounded-sm p-1 transition-colors"
											onclick={() => copyToClipboard(call?.called_number || '')}
											title={m.common_copy()}
										>
											{#if copiedNumber === call.called_number}
												<Check class="text-success h-3.5 w-3.5" />
											{:else}
												<Copy class="h-3.5 w-3.5" />
											{/if}
										</button>
									</div>
								</div>
								{#if call.outgoing_number}
									<div class="flex items-center justify-between">
										<span class="text-muted-foreground text-sm"
											>{call.direction === CallDirection.OUTGOING ? m.common_from() : m.common_to()}</span
										>
										<div class="flex items-center gap-2">
											<span class="text-muted-foreground font-mono">{call.outgoing_number}</span>
											<button
												type="button"
												class="text-muted-foreground hover:text-foreground cursor-pointer rounded-sm p-1 transition-colors"
												onclick={() => copyToClipboard(call?.outgoing_number || '')}
												title={m.common_copy()}
											>
												{#if copiedNumber === call.outgoing_number}
													<Check class="text-success h-3.5 w-3.5" />
												{:else}
													<Copy class="h-3.5 w-3.5" />
												{/if}
											</button>
										</div>
									</div>
								{/if}
							</div>
						</div>

						<!-- Assistant Config (snapshot at call time; full timeline for team handoffs) -->
						{#if call.assistant_config}
							<div class="bg-muted/50 rounded-xl p-4">
								<div class="mb-3 flex items-center justify-between">
									<div class="flex items-center gap-2">
										<User class="text-muted-foreground h-4 w-4" />
										<span class="text-muted-foreground text-sm font-medium">
											{isTeamCall ? m.calls_details_participants() : m.calls_details_assistantconfig()}
										</span>
									</div>
									{#if call.assistant_id && !isTeamCall}
										<a
											href="/dashboard/assistants/{call.assistant_id}"
											class="text-muted-foreground hover:text-primary inline-flex items-center gap-1 text-xs transition-colors"
										>
											{m.calls_details_viewcurrentconfig()}
											<ExternalLink class="h-3 w-3" />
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

						<!-- Stats Grid -->
						<div class="grid grid-cols-3 gap-4">
							<div class="bg-muted/30 rounded-xl p-3 text-center">
								<div class="text-foreground text-2xl font-bold">{displayDuration}</div>
								<div class="text-muted-foreground mt-0.5 text-xs">{m.calls_details_duration()}</div>
							</div>
							<div class="bg-muted/30 rounded-xl p-3 text-center">
								<div class="text-foreground text-2xl font-bold">{displayCost}</div>
								<div class="text-muted-foreground mt-0.5 text-xs">{displayCostLabel}</div>
							</div>
							<div class="bg-muted/30 rounded-xl p-3 text-center">
								<div class="text-foreground text-2xl font-bold">
									{#if call.latency}
										{formatLatency(call.latency.median_ms)}
									{:else}
										—
									{/if}
								</div>
								<div class="text-muted-foreground mt-0.5 text-xs">{m.calls_details_latency()}</div>
							</div>
						</div>

						<!-- Timeline -->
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

						<!-- Call SID -->
						{#if call.call_sid}
							<div class="border-t pt-3">
								<div class="flex items-center justify-between text-sm">
									<span class="text-muted-foreground">{m.calls_details_callsid()}</span>
									<code class="bg-muted rounded-sm px-2 py-1 font-mono text-xs">{call.call_sid}</code>
								</div>
							</div>
						{/if}

						<!-- Summary -->
						{#if call.summary}
							<SummarySection summary={call.summary} class="border-t pt-4" />
						{/if}

						<!-- Mood (Sentiment badge + wave) -->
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

						<!-- Audio Player -->
						{#if call.status === CallStatus.COMPLETED}
							<RecordingSection
								bind:this={audioPlayerRef}
								bind:currentTime={audioCurrentTime}
								bind:isLoaded={audioIsLoaded}
								bind:audioDuration={audioActualDuration}
								callId={call.id}
								peaks={call.recording_peaks}
								recordingDuration={call.recording_duration}
								class="border-t pt-4"
							/>
						{/if}
					</CardContent>
				</Card>
			</div>

			<!-- Transcript -->
			<div bind:this={rightColumnEl} class="flex flex-col overflow-hidden">
				<Card class="flex h-full flex-col overflow-hidden">
					<CardHeader>
						<div class="flex flex-wrap items-center justify-between gap-2">
							<CardTitle class="text-lg">{m.calls_details_conversation()}</CardTitle>

							{#if call.messages && Array.isArray(call.messages) && call.messages.length > 0}
								<!-- Legend — matches the bubble colors in ChatBubble (primary for
								     caller, muted for assistant). A single color swatch each keeps
								     the two roles visually distinct; the assistant avatar used to
								     share the brand colour and blended with the customer dot. -->
								<div class="text-muted-foreground flex items-center gap-3 text-xs">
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
						</div>
					</CardHeader>
					<CardContent class="flex min-h-0 flex-1 flex-col overflow-hidden">
						{#if call.messages && Array.isArray(call.messages) && call.messages.length > 0}
							<!-- Messages with smart grouping (memoized: see messageRows / displayMessages $derived) -->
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
										{:else}
											<div data-message-index={row.convIndex}>
												<ChatBubble
													content={row.content}
													role={row.speaker === Speaker.CALLER ? 'caller' : 'assistant'}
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

							<!-- Whisper input panel (only for live calls) -->
							{#if isLive}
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

<!-- Assistant Config Modal (entry snapshot, or the chosen handoff segment for team calls) -->
{#if selectedConfig}
	<Dialog
		bind:open={showConfigModal}
		title={selectedConfigName}
		description={m.calls_details_assistantconfig()}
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
