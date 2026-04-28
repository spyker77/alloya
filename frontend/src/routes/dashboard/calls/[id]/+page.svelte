<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { callStatusLabel, callEndReasonLabel } from '$lib/i18n/lookups.js';
	import { getLocale } from '$lib/i18n/runtime';
	import { page } from '$app/state';
	import { cancelCall, getAssistant, getCall, getCallRecording, hangupCall, sendWhisper } from '$lib/api/generated';
	import type {
		AssistantResponse as Assistant,
		CallResponse as Call,
		MessageResponse as CallMessage,
		MoodPointResponse as MoodPoint
	} from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { liveWebSocket } from '$lib/stores/websocket.svelte';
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
		computeAllOffsets,
		findActiveMessageIndex,
		buildMoodSyncData,
		formatCostMinor,
		type MessageOffset
	} from '$lib/utils';
	import {
		getStatusBadgeVariant,
		Speaker,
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
	// Fetched lazily once the call (and its ``assistant_id``) is known. The
	// call payload itself only carries a snapshot of config for historical
	// accuracy — avatar/role live on the live assistant record so we pull
	// those separately. ``null`` keeps the UI in a graceful "no identity
	// yet" state (DiceBear fallback keyed on id still renders).
	let assistant: Assistant | null = $state(null);
	let isLoading = $state(true);
	let error = $state('');
	let isDownloading = $state(false);
	let isDownloadingTranscript = $state(false);
	let downloadError = $state('');
	let isHangingUp = $state(false);
	let isCancelling = $state(false);
	let isLive = $state(false);
	let liveDurationSeconds = $state<number | null>(null);
	let liveCost = $state<number | null>(null);

	// Current locale, cached once per reactive run. ``getLocale()`` is cheap
	// but each call still reads module state; pulling it through a ``$derived``
	// keeps the ``toLocaleTimeString(locale, …)`` call sites below in lockstep
	// for the moment a second locale ships (the resolver becomes dynamic).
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

	// Live audio listening
	let audioListen: AudioListenStore | null = $state(null);

	// Whisper state
	let whisperText = $state('');
	let isSendingWhisper = $state(false);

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

	async function handleSendWhisper(text: string) {
		if (!call?.id || !text.trim() || isSendingWhisper) return;
		isSendingWhisper = true;
		try {
			await sendWhisper({ path: { call_id: call.id }, body: { text: text.trim() }, throwOnError: true });
			whisperText = '';
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtosendwhisper()));
		} finally {
			isSendingWhisper = false;
		}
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

	/** Subscribe to WebSocket events for a live/queued call.
	 *  Returns a cleanup function that tears down all subscriptions.
	 *
	 *  Events may arrive before the REST call completes (`call` is still null).
	 *  We buffer those early events and replay them once `markReady()` is called
	 *  with the REST-loaded call object.  This eliminates the race where early
	 *  transcript_update / call_started / call_ended events are silently dropped.
	 */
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

		/** Append a transcript message to the current `call`, deduplicating. */
		function appendTranscript(msg: { speaker: string; message: string; audio_offset_ms?: number | null }) {
			if (!call || !msg.speaker) return;
			const messages = call.messages || [];
			const last = messages[messages.length - 1];
			if (last && last.speaker === msg.speaker && last.content === (msg.message || '')) return;
			const newMessage: CallMessage = {
				speaker: msg.speaker as CallMessage['speaker'],
				content: msg.message || '',
				sequence: messages.length,
				created_at: new Date().toISOString(),
				audio_offset_ms: msg.audio_offset_ms ?? null
			};
			call = { ...call, messages: [...messages, newMessage] };
		}

		/** Process a single event (used both live and during replay). */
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
					// Apply all available WS fields immediately for fast UI feedback.
					// This ensures summary, mood curve, recording, etc. are visible
					// even if the REST re-fetch below fails.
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

		/** Enqueue or handle immediately depending on readiness. */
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

		// Re-sync after WebSocket reconnection — events may have been lost.
		// Uses subscribe_call (same channel as live events) instead of REST
		// to avoid the REST+WS race that the snapshot pattern was designed to prevent.
		// The call_snapshot handler above handles subsequent snapshots directly.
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

		/** Call once initial data is available.  Replays any buffered events. */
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

	async function handleHangup() {
		if (!call?.id || isHangingUp) return;
		isHangingUp = true;
		try {
			await hangupCall({ path: { call_id: call.id }, throwOnError: true });
			// No toast here — the call_ended WebSocket event will deliver analysis data and show the toast.
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtohangup()));
		} finally {
			isHangingUp = false;
		}
	}

	async function handleCancel() {
		if (!call?.id || isCancelling) return;
		isCancelling = true;
		try {
			await cancelCall({ path: { call_id: call.id }, throwOnError: true });
			toast.success(m.toasts_callcancelled());
			// Refresh from server - backend has already updated the database
			call = await getCall({ path: { call_id: page.params.id ?? '' }, throwOnError: true });
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtocancelcall()));
		} finally {
			isCancelling = false;
		}
	}

	async function handleDownloadRecording() {
		if (!call) return;
		isDownloading = true;
		downloadError = '';

		try {
			const { url: presignedUrl } = await getCallRecording({
				path: { call_id: call.id },
				throwOnError: true
			});
			const recordingResponse = await fetch(presignedUrl);
			if (!recordingResponse.ok) throw new Error('Failed to download recording');
			const blob = await recordingResponse.blob();
			downloadBlob(blob, `call_${call.id}.mp3`);
			toast.success(m.toasts_recordingdownloaded());
		} catch (err) {
			downloadError = getErrorMessage(err, m.errors_failedtodownload());
		} finally {
			isDownloading = false;
		}
	}

	function handleDownloadTranscript() {
		if (!call?.messages || !Array.isArray(call.messages) || call.messages.length === 0) return;

		isDownloadingTranscript = true;

		try {
			// Format transcript as readable text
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

			// Only include caller and assistant messages in transcript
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
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtodownload()));
		} finally {
			isDownloadingTranscript = false;
		}
	}

	// --- Sync modes ---
	// Audio sync: playhead tracking + waveform seek (requires recording).
	// Mood sync: click mood ↔ highlight transcript (works with or without recording).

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

	/** Map caller-only index (from mood_curve.caller_turn_index) → conversation message index.
	 *  mood_curve uses "caller messages only" indexing, but the transcript renders all
	 *  conversation messages (caller + assistant). This bridges the two. */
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

	/** Combined flag: transcript messages are interactive when either sync mode is active. */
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

	// --- Audio ↔ Mood curve sync ---

	/** Use the browser's actual audio duration for playhead calculations
	 *  so the mood curve playhead stays aligned with WaveSurfer's cursor.
	 *  Falls back to the backend's recording_duration when not yet available. */
	const effectiveDuration = $derived.by(() => {
		if (audioActualDuration > 0) return audioActualDuration;
		const c = call;
		return c?.recording_duration ?? 0;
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

	/** Synced mood curve data.  Uses audio-time fractions when recording exists
	 *  (playhead stays in lockstep with waveform), index-based fractions otherwise. */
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

	// Pull the live assistant record (for avatar + role tint) once we know
	// which assistant handled the call. Silently ignore failures — the
	// Avatar component gracefully falls back to the DiceBear seed.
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

<div class="space-y-8">
	<PageHeader backHref="/dashboard/calls" title={m.calls_calldetails()} description={m.calls_details_callinformation()}>
		{#snippet actions()}
			{#if call?.status === CallStatus.COMPLETED}
				<Button variant="outline" onclick={handleDownloadRecording} disabled={isDownloading}>
					{#if isDownloading}
						<div class="mr-2 h-4 w-4 animate-spin rounded-full border-2 border-current border-t-transparent"></div>
					{:else}
						<Download class="mr-2 h-4 w-4" />
					{/if}
					{m.calls_details_downloadaudio()}
				</Button>
			{/if}
			{#if call?.status !== CallStatus.PROCESSING && call?.messages && Array.isArray(call.messages) && call.messages.length > 0}
				<Button variant="outline" onclick={handleDownloadTranscript} disabled={isDownloadingTranscript}>
					{#if isDownloadingTranscript}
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
				<Button variant="destructive" onclick={handleHangup} disabled={isHangingUp}>
					{#if isHangingUp}
						<Spinner size="sm" class="mr-2" />
						{m.calls_details_hangingup()}
					{:else}
						<PhoneOff class="mr-2 h-4 w-4" />
						{m.calls_details_hangup()}
					{/if}
				</Button>
			{/if}
			{#if call?.status === CallStatus.SCHEDULED || call?.status === CallStatus.QUEUED}
				<Button variant="destructive" onclick={handleCancel} disabled={isCancelling}>
					{#if isCancelling}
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
		<div class="border-warning/20 bg-warning-muted text-warning rounded-md border p-4">
			<div class="flex items-center gap-2">
				<CircleAlert class="h-4 w-4" />
				{downloadError}
			</div>
		</div>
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
								<div class="skeleton-shimmer mb-2 h-5 w-32 rounded"></div>
								<div class="skeleton-shimmer h-4 w-24 rounded"></div>
							</div>
						</div>
						<div class="skeleton-shimmer h-6 w-20 rounded-full"></div>
					</div>
				</CardHeader>
				<CardContent class="space-y-5">
					<div class="skeleton-shimmer h-24 rounded-lg"></div>
					<div class="grid grid-cols-3 gap-4">
						{#each Array(3) as _, i (i)}
							<div class="skeleton-shimmer h-20 rounded-lg"></div>
						{/each}
					</div>
					<div class="space-y-3">
						{#each Array(2) as _, i (i)}
							<div class="skeleton-shimmer h-8 rounded"></div>
						{/each}
					</div>
				</CardContent>
			</Card>
			<Card>
				<CardHeader>
					<div class="skeleton-shimmer mb-2 h-6 w-32 rounded"></div>
					<div class="skeleton-shimmer h-4 w-24 rounded"></div>
				</CardHeader>
				<CardContent>
					<div class="space-y-3">
						{#each Array(5) as _, i (i)}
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
											class="text-muted-foreground hover:text-foreground cursor-pointer rounded p-1 transition-colors"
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
												class="text-muted-foreground hover:text-foreground cursor-pointer rounded p-1 transition-colors"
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

						<!-- Assistant Config (snapshot at call time) -->
						{#if call.assistant_config}
							<div class="bg-muted/50 rounded-xl p-4">
								<div class="mb-3 flex items-center justify-between">
									<div class="flex items-center gap-2">
										<User class="text-muted-foreground h-4 w-4" />
										<span class="text-muted-foreground text-sm font-medium">{m.calls_details_assistantconfig()}</span>
									</div>
									{#if call.assistant_id}
										<a
											href="/dashboard/assistants/{call.assistant_id}"
											class="text-muted-foreground hover:text-primary inline-flex items-center gap-1 text-xs transition-colors"
										>
											{m.calls_details_viewcurrentconfig()}
											<ExternalLink class="h-3 w-3" />
										</a>
									{/if}
								</div>
								<button
									type="button"
									class="hover:bg-muted -mx-2 flex w-[calc(100%+1rem)] items-center gap-3 rounded-md p-2 text-left transition-colors"
									onclick={() => (showConfigModal = true)}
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
									<code class="bg-muted rounded px-2 py-1 font-mono text-xs">{call.call_sid}</code>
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
							{@const displayMessages = call.messages.filter((m) => isConversationMessage(m) || isWhisperMessage(m))}
							{@const conversationMessages = call.messages.filter(isConversationMessage)}
							<!-- Messages with smart grouping -->
							<MessageList bind:this={messageListRef} messages={displayMessages} class="flex-1">
								<div class="space-y-2 px-2 py-1">
									{#each displayMessages as message, index (index)}
										{#if isWhisperMessage(message)}
											<div
												class="border-muted/50 text-muted-foreground flex items-center justify-center gap-1.5 border-b border-dashed py-1.5 text-xs"
											>
												<span class="font-semibold tracking-wide uppercase">{m.whisper_label()}</span>
												<span>{getWhisperText(message)}</span>
											</div>
										{:else}
											{@const convIndex = conversationMessages.indexOf(message)}
											{@const prevConv = displayMessages.slice(0, index).filter(isConversationMessage).at(-1)}
											{@const nextConv = displayMessages.slice(index + 1).find(isConversationMessage)}
											{@const isFirstInGroup = !prevConv || prevConv.speaker !== message.speaker}
											{@const isLastInGroup = !nextConv || nextConv.speaker !== message.speaker}

											<div data-message-index={convIndex}>
												<ChatBubble
													content={message.content}
													role={message.speaker === Speaker.CALLER ? 'caller' : 'assistant'}
													{isFirstInGroup}
													{isLastInGroup}
													timestamp={formatMessageTime(message.created_at)}
													active={isSyncEnabled && activeMessageIndex === convIndex}
													onclick={isSyncEnabled ? () => handleMessageClick(convIndex) : undefined}
													class={isFirstInGroup && index !== 0 ? 'mt-4' : ''}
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
												disabled={isSendingWhisper}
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
											disabled={isSendingWhisper}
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
											disabled={!whisperText.trim() || isSendingWhisper}
											onclick={() => handleSendWhisper(whisperText)}
											aria-label={m.whisper_send()}
										>
											{#if isSendingWhisper}
												<Spinner size="sm" />
											{:else}
												<SendHorizontal class="h-4 w-4" />
											{/if}
										</Button>
									</div>
								</div>
							{/if}
						{:else}
							<div class="text-muted-foreground py-12 text-center">
								<MessageSquare class="mx-auto mb-4 h-12 w-12 opacity-50" strokeWidth={1.5} />
								<p>{m.calls_details_nomessages()}</p>
								<p class="mt-1 text-sm">
									{#if call.status === CallStatus.ERROR}
										{m.calls_details_callfaileddescription()}
									{:else if call.status === CallStatus.PROCESSING}
										{m.calls_details_callinprogressdescription()}
									{:else}
										{m.calls_details_nomessagesdescription()}
									{/if}
								</p>
							</div>
						{/if}
					</CardContent>
				</Card>
			</div>
		</div>
	{/if}
</div>

<!-- Assistant Config Modal -->
{#if call?.assistant_config}
	<Dialog
		bind:open={showConfigModal}
		title={call.assistant_config.name}
		description={m.calls_details_assistantconfig()}
		class="max-w-2xl"
	>
		<div class="max-h-[60vh] overflow-auto">
			<pre class="bg-muted text-foreground overflow-x-auto rounded-lg p-4 text-sm">{JSON.stringify(
					call.assistant_config,
					null,
					2
				)}</pre>
		</div>
	</Dialog>
{/if}
