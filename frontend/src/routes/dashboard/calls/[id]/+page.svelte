<script lang="ts">
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import DashboardPageMeta from '#lib/components/DashboardPageMeta.svelte';
	import { callCostLabel, callEndReasonLabel } from '#lib/i18n/lookups-dashboard.js';
	import { callCounterparty, callOwnNumber } from '#lib/utils/conversation.js';
	import { page } from '$app/state';
	import { tick, untrack } from 'svelte';
	import { scrollBehavior } from '#lib/motion.js';
	import type { Snapshot } from './$types';
	import { findMessageIndexByOffset, CALL_MOMENT_PARAM, isPlainCallNavigation } from '#lib/utils/call-deeplink.js';
	import { cancelCall, getAssistant, getCall, getCallRecording, hangupCall } from '#lib/api/generated/index.js';
	import type {
		AssistantResponse as Assistant,
		CallResponse,
		MessageResponse,
		MoodPointResponse as MoodPoint
	} from '#lib/api/generated/index.js';
	import { toast } from 'svelte-sonner';
	import { liveWebSocket } from '#lib/stores/websocket.svelte.js';
	import { auth } from '#lib/stores/auth.svelte.js';
	import { authRoute } from '#lib/utils/auth-navigation.js';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import WhisperComposer from '#lib/components/calls/whisper-composer.svelte';
	import ActionOutcomeRow from '#lib/components/calls/action-outcome.svelte';
	import AssistantConfigSnapshot from '#lib/components/calls/assistant-config-snapshot.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { CopyButton } from '#lib/components/ui/copy-button/index.js';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import { StatusBadge } from '#lib/components/ui/status-badge/index.js';
	import { MoodSection } from '#lib/components/ui/mood-section/index.js';
	import { SummarySection } from '#lib/components/ui/summary-section/index.js';
	import { RecordingSection, recordingState } from '#lib/components/ui/recording-section/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { MessageList } from '#lib/components/ui/message-list/index.js';
	import { Alert } from '#lib/components/ui/alert/index.js';
	import { ChatBubble } from '#lib/components/ui/chat-bubble/index.js';
	import { PageHeader } from '#lib/components/ui/page-header/index.js';
	import { Dialog } from '#lib/components/ui/dialog/index.js';
	import { Avatar } from '#lib/components/ui/avatar/index.js';
	import { SectionEmpty } from '#lib/components/ui/empty-state/index.js';
	import { HandoverDivider } from '#lib/components/ui/handover-divider/index.js';
	import {
		downloadBlob,
		getErrorMessage,
		formatDate,
		formatDuration,
		formatLatency,
		formatRelativeTime,
		parseUTCDate,
		formatMessageTime,
		isConversationTurn,
		isDisplayableMessage,
		buildTranscriptRows,
		computeAllOffsets,
		findActiveMessageIndex,
		buildMoodSyncData,
		formatCostMinor,
		type MessageOffset,
		speakerRole,
		mergeTranscriptRow
	} from '#lib/utils/index.js';
	import {
		CallDirection,
		CallStatus,
		CALL_TERMINAL_STATUS,
		LIVE_TIMER_INTERVAL_MS,
		MessageKind,
		Speaker,
		type CallStatusType,
		type SpeakerType
	} from '#lib/constants.js';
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
		User,
		Clock,
		MessageSquare,
		Headphones
	} from '@lucide/svelte';
	import { AudioListenStore } from '#lib/stores/audio-listen.svelte.js';

	type CallMessage = Omit<MessageResponse, 'updated_at'> & { updated_at: string | null };
	type Call = Omit<CallResponse, 'messages'> & { messages: CallMessage[] };
	let call: Call | null = $state(null);
	let assistant: Assistant | null = $state(null);
	let isLoading = $state(true);
	let error = $state('');
	let downloadError = $state('');
	let isLive = $state(false);
	let liveDurationSeconds = $state<number | null>(null);
	let liveCost = $state<number | null>(null);

	const displayDuration = $derived.by(() => {
		if (isLive && liveDurationSeconds !== null) return formatDuration(liveDurationSeconds);
		if (!call?.started_at) return '—';
		return formatDuration(call?.duration ?? 0);
	});
	const displayCost = $derived.by(() => {
		if (isLive && liveCost !== null) return formatCostMinor(liveCost, call?.currency ?? 'RUB');
		if (call && typeof call.billed_cost === 'number') return callCostLabel(call.billed_cost, call.currency);
		return '—';
	});
	const displayCostLabel = $derived(m.calls_details_cost());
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

	let audioPlayerRef: ReturnType<typeof RecordingSection> | null = $state(null);
	let messageListRef: ReturnType<typeof MessageList> | null = $state(null);
	let audioCurrentTime = $state(0);
	let audioIsLoaded = $state(false);
	let audioActualDuration = $state(0);
	let activeMessageIndex = $state(-1);
	let restoredPlayback = $state<{ callId: string; position: number } | null>(null);
	const callsListOrigin = $derived(page.state.callsListOrigin);
	const hasListOrigin = $derived(
		callsListOrigin !== undefined &&
			callsListOrigin.callId === page.params.id &&
			/^\/dashboard\/calls(?:[?#]|$)/.test(callsListOrigin.href)
	);
	const backHref = $derived(hasListOrigin ? callsListOrigin!.href : '/dashboard/calls');
	function backToCalls(event: MouseEvent) {
		if (!hasListOrigin || !isPlainCallNavigation(event)) return;
		event.preventDefault();
		history.back();
	}
	export const snapshot: Snapshot<{ callId: string; position: number }> = {
		capture: () => ({
			callId: call?.id ?? page.params.id ?? '',
			position: restoredPlayback?.position ?? audioCurrentTime
		}),
		restore: (saved) => {
			if (saved?.callId !== page.params.id || !Number.isFinite(saved.position) || saved.position < 0) return;
			if (page.url.searchParams.has(CALL_MOMENT_PARAM)) return;
			restoredPlayback = saved;
		}
	};
	$effect(() => {
		if (!audioIsLoaded || !audioPlayerRef || restoredPlayback?.callId !== call?.id) return;
		const saved = restoredPlayback;
		if (!saved) return;
		restoredPlayback = null;
		audioPlayerRef.seekTo(saved.position);
	});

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

	function syncLiveState() {
		const active = call?.status === CallStatus.PROCESSING;
		if (active && !isLive) startLiveTimer();
		if (!active) {
			stopLiveTimer();
			liveCost = null;
			audioListen?.disconnect();
		}
		isLive = active;
	}

	let leftColumnEl: HTMLElement | null = $state(null);
	let rightColumnEl: HTMLElement | null = $state(null);

	function syncColumnHeights() {
		if (!leftColumnEl || !rightColumnEl) return;
		rightColumnEl.style.removeProperty('height');
		const columns = getComputedStyle(leftColumnEl.parentElement!).gridTemplateColumns.split(' ');
		if (columns.length < 2) return;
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

	function setupLiveUpdates(callId: string): {
		cleanup: () => void;
		markReady: (initialCall: Call) => void;
		snapshotPromise: Promise<Call | null>;
	} {
		const unsubs: Array<() => void> = [];
		let ready = false;
		let disposed = false;
		let endRefresh: Promise<Call> | null = null;
		const pendingEvents: Array<{ type: string; event: unknown }> = [];

		function acceptSnapshot(data: Call, acceptDetails: boolean) {
			if (disposed || data.id !== callId || page.params.id !== callId) return;
			let messages = call?.messages ?? [];
			for (const message of data.messages) {
				messages = mergeTranscriptRow(
					messages,
					message,
					false,
					(row) => row,
					message,
					() => message
				);
			}
			const current =
				call && (!acceptDetails || (CALL_TERMINAL_STATUS[call.status] && !CALL_TERMINAL_STATUS[data.status]))
					? call
					: data;
			call = { ...current, messages };
			syncLiveState();
		}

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
					acceptSnapshot(data, true);
				}
			})
		);

		function appendTranscript(msg: {
			speaker: string;
			kind: string;
			message: string;
			interrupted?: boolean;
			sequence?: number | null;
			created_at?: string | null;
			updated_at?: string | null;
			action_outcome?: CallMessage['action_outcome'];
			audio_offset_ms?: number | null;
			replaces_open_turn?: boolean;
		}) {
			if (!call || !msg.speaker) return;
			const rows = call.messages || [];
			const content = msg.message || '';
			const interrupted = Boolean(msg.interrupted);
			const messages = mergeTranscriptRow(
				rows,
				{ speaker: msg.speaker, content, interrupted, sequence: msg.sequence, updated_at: msg.updated_at },
				Boolean(msg.replaces_open_turn),
				(row) => row,
				{
					speaker: msg.speaker as CallMessage['speaker'],
					kind: (msg.kind ?? MessageKind.SPEECH) as CallMessage['kind'],
					content,
					interrupted,
					sequence: msg.sequence ?? rows.reduce((max, row) => Math.max(max, row.sequence), -1) + 1,
					created_at: msg.created_at ?? new Date().toISOString(),
					updated_at: msg.updated_at ?? null,
					audio_offset_ms: msg.audio_offset_ms ?? null,
					action_outcome: msg.action_outcome ?? null
				},
				(current) => ({ ...current, content, interrupted, updated_at: msg.updated_at ?? null })
			);
			if (messages === rows) return;
			call = { ...call, messages };
		}

		function handleEvent(type: string, evt: unknown) {
			if (type === 'call_started') {
				const e = evt as Extract<import('#lib/stores/websocket.svelte.js').WebSocketEvent, { type: 'call_started' }>;
				if (e.call_id === callId && call && !CALL_TERMINAL_STATUS[call.status]) {
					call = { ...call, status: CallStatus.PROCESSING as CallStatusType };
					syncLiveState();
					if (!call.messages || call.messages.length === 0) {
						for (const m of e.data.messages || []) {
							appendTranscript(m);
						}
					}
				}
			} else if (type === 'transcript_update') {
				const e = evt as Extract<
					import('#lib/stores/websocket.svelte.js').WebSocketEvent,
					{ type: 'transcript_update' }
				>;
				if (e.call_id === callId) {
					appendTranscript(e.message);
				}
			} else if (type === 'call_ended') {
				const e = evt as Extract<import('#lib/stores/websocket.svelte.js').WebSocketEvent, { type: 'call_ended' }>;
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

					const refresh = getCall({ path: { call_id: callId }, throwOnError: true });
					endRefresh = refresh;
					refresh.then((fresh) => acceptSnapshot(fresh, endRefresh === refresh)).catch(() => {});
				}
			} else if (type === 'call_status_update') {
				const e = evt as Extract<
					import('#lib/stores/websocket.svelte.js').WebSocketEvent,
					{ type: 'call_status_update' }
				>;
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
			disposed = true;
			endRefresh = null;
			unsubs.forEach((fn) => fn());
			stopLiveTimer();
			liveCost = null;
			audioListen?.disconnect();
			isLive = false;
		};

		const markReady = (initialCall: Call) => {
			snapshotResolve = null;
			acceptSnapshot(initialCall, true);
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
		{ onError: (err) => getErrorMessage(err, m.errors_failedtohangup()), toast: true }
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

			const conversationMessages = call.messages.filter(isConversationTurn);
			for (const message of conversationMessages) {
				const speaker = speakerLabel(message.speaker);
				const timestamp = formatMessageTime(message.created_at);
				lines.push(`[${timestamp}] ${speaker}:`);
				lines.push(message.content);
				lines.push('');
			}

			const transcriptText = lines.join('\n');
			const blob = new Blob([transcriptText], { type: 'text/plain;charset=utf-8' });
			downloadBlob(blob, `transcript-${call.id.slice(0, 8)}.txt`);
			toast.success(m.toasts_transcriptdownloaded());
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtodownload()), toast: true }
	);

	$effect(() => {
		if (cancelAction.error) toast.error(cancelAction.error);
	});
	$effect(() => {
		if (downloadAction.error) downloadError = downloadAction.error;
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
		return call?.messages?.filter(isConversationTurn) ?? [];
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

	const moodCurve = $derived.by((): MoodPoint[] => {
		const points: MoodPoint[] = call?.mood_curve ?? [];
		return points.filter((p) => callerToConvIndex[p.caller_turn_index] !== undefined);
	});

	const isMoodSyncEnabled = $derived.by(() => {
		return call?.status === CallStatus.COMPLETED && moodCurve.length > 0 && convMessages.length > 1;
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
		return computeAllOffsets(c.messages.filter(isConversationTurn), c.started_at, c.ended_at, c.recording_duration);
	});

	$effect(() => {
		if (!hasRecordingTimeline) {
			if (!isMoodSyncEnabled && activeMessageIndex !== -1) activeMessageIndex = -1;
			return;
		}
		const newIndex =
			!hasOperatorTurns && transcriptEndsAtSeconds !== null && audioCurrentTime >= transcriptEndsAtSeconds
				? -1
				: findActiveMessageIndex(messageOffsets, audioCurrentTime);
		if (newIndex !== activeMessageIndex) activeMessageIndex = newIndex;
	});

	$effect(() => {
		if (activeMessageIndex < 0 || !messageListRef) return;
		if (messageListRef.getIsUserScrolledUp()) return;
		messageListRef.scrollToIndex(activeMessageIndex);
	});

	function handleMessageClick(index: number) {
		restoredPlayback = null;
		momentCued = true;
		if (hasRecordingTimeline && messageOffsets[index]) {
			audioCurrentTime = messageOffsets[index].offsetSeconds;
			if (isAudioSyncEnabled) audioPlayerRef?.seekTo(audioCurrentTime);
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
		const turns = (call?.messages ?? []).filter(isConversationTurn);
		const idx = findMessageIndexByOffset(turns, Number(raw));
		if (idx >= 0) handleMessageClick(idx);
	});

	let actionCued: string | null = null;
	$effect(() => {
		const raw = page.url.searchParams.get('sequence');
		const currentCall = call;
		if (!currentCall || raw === null || !/^\d+$/.test(raw)) return;
		const sequence = Number(raw);
		if (!Number.isSafeInteger(sequence)) return;
		const id = `call-action-${currentCall.id}-${sequence}`;
		if (
			actionCued === id ||
			!currentCall.messages.some((message) => message.kind === MessageKind.ACTION && message.sequence === sequence)
		)
			return;
		let disposed = false;
		let frame: number | undefined;
		void tick().then(() => {
			if (disposed) return;
			frame = requestAnimationFrame(() => {
				const target = document.getElementById(id);
				if (disposed || !target) return;
				actionCued = id;
				target.scrollIntoView({ behavior: scrollBehavior(), block: 'center' });
				target.focus({ preventScroll: true });
			});
		});
		return () => {
			disposed = true;
			if (frame !== undefined) cancelAnimationFrame(frame);
		};
	});

	const effectiveDuration = $derived.by(() => {
		const serverDuration = call?.recording_duration ?? 0;
		if (serverDuration > 0) return serverDuration;
		return Number.isFinite(audioActualDuration) && audioActualDuration > 0 ? audioActualDuration : 0;
	});

	const hasRecordingTimeline = $derived(effectiveDuration > 0 && messageOffsets.length > 0);

	const moodEndFraction = $derived(
		hasRecordingTimeline && !hasOperatorTurns && transcriptEndsAtSeconds !== null
			? Math.min(1, transcriptEndsAtSeconds / effectiveDuration)
			: 1
	);

	const moodProgress = $derived.by(() => {
		if (hasRecordingTimeline) {
			return audioCurrentTime / effectiveDuration;
		}
		if (isMoodSyncEnabled && activeMessageIndex >= 0 && convMessages.length > 1) {
			return activeMessageIndex / (convMessages.length - 1);
		}
		return -1;
	});

	function handleMoodSeek(fraction: number) {
		restoredPlayback = null;
		momentCued = true;
		if (hasRecordingTimeline) {
			audioCurrentTime = fraction * effectiveDuration;
			if (isAudioSyncEnabled) audioPlayerRef?.seekTo(audioCurrentTime);
		} else if (isMoodSyncEnabled) {
			const targetIndex = Math.round(fraction * (convMessages.length - 1));
			activeMessageIndex = targetIndex;
			messageListRef?.scrollToIndex(targetIndex);
		}
	}

	const moodSyncData = $derived.by((): { points: MoodPoint[]; fractions: number[] } | undefined => {
		if (moodCurve.length === 0) return undefined;

		if (hasRecordingTimeline) {
			return buildMoodSyncData(moodCurve, (p) => {
				const offset = messageOffsets[callerToConvIndex[p.caller_turn_index]];
				return offset ? Math.min(offset.offsetSeconds / effectiveDuration, 1) : NaN;
			});
		}

		if (isMoodSyncEnabled && convMessages.length > 1) {
			const maxIdx = convMessages.length - 1;
			return buildMoodSyncData(moodCurve, (p) => Math.min(callerToConvIndex[p.caller_turn_index] / maxIdx, 1));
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
			} catch {}
		})();
		return () => {
			cancelled = true;
		};
	});

	$effect(() => {
		let live: ReturnType<typeof setupLiveUpdates> | undefined;
		const callId = page.params.id ?? '';
		let cancelled = false;
		untrack(() => {
			isLoading = true;
			error = '';
			call = null;
			assistant = null;
			audioCurrentTime = 0;
			audioIsLoaded = false;
			audioActualDuration = 0;
			activeMessageIndex = -1;
			momentCued = false;
			if (restoredPlayback?.callId !== callId) restoredPlayback = null;
		});
		(async () => {
			live = setupLiveUpdates(callId);

			let initialCall: Call | null = null;
			const SNAPSHOT_TIMEOUT_MS = 3000;

			const sent = liveWebSocket.send({ type: 'subscribe_call', call_id: callId });
			if (sent) {
				initialCall = await Promise.race([
					live.snapshotPromise,
					new Promise<null>((resolve) => setTimeout(() => resolve(null), SNAPSHOT_TIMEOUT_MS))
				]);
			}
			if (cancelled) return;

			if (!initialCall) {
				try {
					initialCall = await getCall({ path: { call_id: callId }, throwOnError: true });
				} catch (err) {
					if (cancelled) return;
					error = getErrorMessage(err, m.errors_failedtoloadcall());
					isLoading = false;
					return;
				}
			}
			if (cancelled) return;

			isLoading = false;

			live.markReady(initialCall);
		})();

		return () => {
			cancelled = true;
			live?.cleanup();
		};
	});
</script>

<DashboardPageMeta title={m.calls_call_title()} />

<div class="space-y-6">
	<PageHeader {backHref} onBackClick={backToCalls} title={m.calls_calldetails()} actionLayout="stack">
		{#snippet actions()}
			{#if call?.status === CallStatus.COMPLETED && recordingState(call.recording_duration, call.assistant_config?.recording_enabled ?? true) === 'player'}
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
		{#if !call && (auth.state.user?.memberships.length ?? 0) > 1}
			<Button variant="outline" href={authRoute('/login', page.url, {})}>{m.calls_choose_workspace()}</Button>
		{/if}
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
		<div class="grid grid-cols-1 gap-6 @4xl:grid-cols-2">
			<Card>
				<CardHeader class="pb-4">
					<div class="flex items-start justify-between">
						<div class="flex items-center gap-3">
							<div class="skeleton-shimmer h-10 w-10 rounded-full"></div>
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
		<div class="grid grid-cols-1 gap-6 @4xl:grid-cols-2">
			<div bind:this={leftColumnEl} class="min-w-0 self-start">
				<Card>
					<CardHeader class="pb-4">
						<div class="flex flex-wrap items-start justify-between gap-2">
							<div class="flex items-center gap-3">
								<div
									class="flex h-10 w-10 items-center justify-center rounded-full {call.direction ===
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
										<CopyButton text={callCounterparty(call)} variant="ghost" />
									</div>
								</div>
								{#if callOwnNumber(call)}
									<div class="flex items-center justify-between">
										<span class="text-muted-foreground text-sm"
											>{call.direction === CallDirection.OUTGOING ? m.common_from() : m.common_to()}</span
										>
										<div class="flex items-center gap-2">
											<span class="text-muted-foreground font-mono">{callOwnNumber(call)}</span>
											<CopyButton text={callOwnNumber(call) || ''} variant="ghost" />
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
										{#each configTimeline as segment, i (i)}
											<button
												type="button"
												class="hover:bg-muted focus-visible:ring-ring -mx-2 flex w-[calc(100%+1rem)] items-center gap-3 rounded-full p-2 text-left transition-colors focus-visible:ring-2 focus-visible:outline-none pointer-coarse:min-h-11"
												onclick={() => openConfig(segment.name, segment.config)}
											>
												<Avatar id={segment.assistant_id || String(i)} name={segment.name || '?'} size="md" />
												<div class="min-w-0 flex-1">
													<div class="font-medium wrap-anywhere">{segment.name || '—'}</div>
													<div class="text-muted-foreground text-xs">
														{i === 0 ? m.calls_details_entry() : m.calls_details_handoff()}
														{#if segment.at}
															· {formatMessageTime(segment.at)}
														{/if}
													</div>
													{#if segment.reason}
														<div class="text-muted-foreground/80 mt-0.5 text-xs wrap-anywhere italic">
															{segment.reason}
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
										class="hover:bg-muted focus-visible:ring-ring -mx-2 flex w-[calc(100%+1rem)] items-center gap-3 rounded-full p-2 text-left transition-colors focus-visible:ring-2 focus-visible:outline-none pointer-coarse:min-h-11"
										onclick={() => openConfig(entryConfig.name, entryConfig)}
									>
										{#if assistant}
											<Avatar id={assistant.id} name={assistant.name} avatarUrl={assistant.avatar_url} size="md" />
										{:else if call.assistant_id}
											<Avatar id={call.assistant_id} name={call.assistant_config.name} size="md" />
										{/if}
										<div class="min-w-0 flex-1">
											<div class="font-medium wrap-anywhere">{call.assistant_config.name}</div>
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

						{#if call.summary}
							<SummarySection summary={call.summary} class="border-t pt-4" />
						{/if}

						{#if call.sentiment || moodCurve.length > 0}
							<MoodSection
								points={isSyncEnabled && moodSyncData ? moodSyncData.points : moodCurve}
								sentiment={call.sentiment}
								sentimentScore={call.sentiment_score}
								progress={isSyncEnabled ? moodProgress : -1}
								timeFractions={isSyncEnabled && moodSyncData ? moodSyncData.fractions : undefined}
								endFraction={moodEndFraction}
								step={hasRecordingTimeline ? 0.05 : 1 / Math.max(1, convMessages.length - 1)}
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

			<div
				bind:this={rightColumnEl}
				class="order-first flex h-[70dvh] min-h-80 min-w-0 flex-col overflow-hidden @4xl:order-last @4xl:h-auto"
			>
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
										{#if row.kind === MessageKind.WHISPER}
											<div
												class="border-muted/50 text-muted-foreground flex min-w-0 flex-wrap items-center justify-center gap-1.5 border-b border-dashed py-1.5 text-xs wrap-anywhere"
											>
												<span class="font-semibold tracking-wide uppercase">{m.whisper_label()}</span>
												<span>{row.whisperText}</span>
											</div>
										{:else if row.kind === MessageKind.ACTION}
											<div
												id={`call-action-${call.id}-${row.key}`}
												tabindex="-1"
												class="focus-visible:ring-ring rounded-lg outline-none focus-visible:ring-2"
											>
												<ActionOutcomeRow outcome={row.outcome} />
											</div>
										{:else if row.kind === MessageKind.HANDOVER}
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
													interrupted={row.interrupted}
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
						{#if isLive}
							<WhisperComposer callId={call?.id ?? null} />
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
			<AssistantConfigSnapshot config={selectedConfig} />
		</div>
	</Dialog>
{/if}
