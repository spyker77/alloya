import { SvelteMap } from 'svelte/reactivity';
import { getLiveCalls, type ActionOutcome } from '$lib/api/generated';
import {
	CallDirection,
	CallStatus,
	CALL_TERMINAL_STATUS,
	COMPLETED_CALL_REMOVAL_DELAY_MS,
	MessageKind,
	type SpeakerType,
	type CallStatusType
} from '$lib/constants';
import * as m from '$lib/i18n/messages-shared';
import { callCounterparty, parseUTCDate, resolveTurnPlacement } from '$lib/utils';
import { liveWebSocket, type WebSocketEvent } from './websocket.svelte';

export interface LiveTranscriptMessage {
	speaker: SpeakerType;
	kind: string;
	content: string;
	interrupted?: boolean;
	sequence: number;
	created_at: string;
	updated_at?: string | null;
	audio_offset_ms?: number | null;
	action_outcome?: ActionOutcome | null;
}

export interface LiveCall {
	id: string;
	calledNumber: string;
	direction: string;
	status: string;
	startTime: Date;
	messages: LiveTranscriptMessage[];
	duration?: number;
	billed_cost?: number;
	currency?: string;
	error?: string;
}

function toLiveMessage(
	raw: {
		speaker: string;
		kind?: string;
		message: string;
		interrupted?: boolean;
		sequence?: number | null;
		created_at?: string | null;
		updated_at?: string | null;
		audio_offset_ms?: number | null;
		action_outcome?: ActionOutcome | null;
	},
	index: number
): LiveTranscriptMessage {
	return {
		speaker: raw.speaker as SpeakerType,
		kind: raw.kind ?? MessageKind.SPEECH,
		content: raw.message,
		interrupted: Boolean(raw.interrupted),
		sequence: raw.sequence ?? index,
		created_at: raw.created_at ?? new Date().toISOString(),
		updated_at: raw.updated_at ?? null,
		audio_offset_ms: raw.audio_offset_ms ?? null,
		action_outcome: raw.action_outcome ?? null
	};
}

class LiveCallsStore {
	#calls = new SvelteMap<string, LiveCall>();
	#unsubscribers: Array<() => void> = [];
	#removalTimeouts = new Set<ReturnType<typeof setTimeout>>();
	#refreshGeneration = 0;
	#pendingRefreshes = 0;

	get sorted(): LiveCall[] {
		return Array.from(this.#calls.values()).sort((a, b) => b.startTime.getTime() - a.startTime.getTime());
	}

	get activeCount(): number {
		let count = 0;
		for (const call of this.#calls.values()) {
			if (call.status === CallStatus.PROCESSING) count++;
		}
		return count;
	}

	get(callId: string): LiveCall | undefined {
		return this.#calls.get(callId);
	}

	has(callId: string): boolean {
		return this.#calls.has(callId);
	}

	start() {
		if (this.#unsubscribers.length > 0) return;
		this.#unsubscribers = [
			liveWebSocket.on('call_started', (event) => this.#onCallStarted(event)),
			liveWebSocket.on('transcript_update', (event) => this.#onTranscriptUpdate(event)),
			liveWebSocket.on('call_ended', (event) => this.#onCallEnded(event)),
			liveWebSocket.on('active_calls', (event) => this.#onActiveCalls(event)),
			liveWebSocket.on('reconnected', () => void this.refresh()),
			liveWebSocket.on('pong', () => {
				if (this.activeCount > 0 && this.#pendingRefreshes === 0) void this.refresh();
			})
		];
		void this.refresh();
	}

	stop() {
		this.#refreshGeneration++;
		this.#unsubscribers.forEach((unsubscribe) => unsubscribe());
		this.#unsubscribers = [];
		this.#removalTimeouts.forEach(clearTimeout);
		this.#removalTimeouts.clear();
		this.#calls.clear();
	}

	async refresh() {
		const generation = ++this.#refreshGeneration;
		const before = new Map(this.#calls);
		this.#pendingRefreshes++;
		try {
			const calls = await getLiveCalls({ throwOnError: true });
			if (generation !== this.#refreshGeneration) return;
			const fresh = new Map<string, LiveCall>(
				calls.map((data) => [
					data.call_id,
					{
						id: data.call_id,
						calledNumber: callCounterparty(data) || m.common_unknown(),
						direction: data.direction || CallDirection.OUTGOING,
						status: CallStatus.PROCESSING,
						startTime: data.started_at ? parseUTCDate(data.started_at) : new Date(),
						messages: (data.messages || []).map(toLiveMessage)
					}
				])
			);

			for (const [id, current] of this.#calls) {
				if (!fresh.has(id) && current === before.get(id)) this.#calls.delete(id);
			}
			for (const call of fresh.values()) this.#acceptSnapshot(call);
		} catch (err) {
			console.error('[LiveCalls] Failed to fetch active calls:', err);
		} finally {
			this.#pendingRefreshes--;
		}
	}

	#acceptSnapshot(snapshot: LiveCall) {
		const current = this.#calls.get(snapshot.id);
		const messages = [...(current?.messages ?? [])];
		for (const message of snapshot.messages) {
			const placement = resolveTurnPlacement(messages, message, false, (row) => row);
			if (placement.action === 'replace') messages[placement.index] = message;
			else if (placement.action === 'append') messages.push(message);
		}
		const call = current && CALL_TERMINAL_STATUS[current.status as CallStatusType] ? current : snapshot;
		this.#calls.set(snapshot.id, { ...call, messages: messages.sort((a, b) => a.sequence - b.sequence) });
	}

	#onCallStarted(event: Extract<WebSocketEvent, { type: 'call_started' }>) {
		this.#acceptSnapshot({
			id: event.call_id,
			calledNumber: callCounterparty(event.data) || m.common_unknown(),
			direction: event.data.direction || CallDirection.OUTGOING,
			status: event.data.status || CallStatus.PROCESSING,
			startTime: event.data.started_at ? parseUTCDate(event.data.started_at) : new Date(event.timestamp),
			messages: (event.data.messages || []).map(toLiveMessage)
		});
	}

	#onTranscriptUpdate(event: Extract<WebSocketEvent, { type: 'transcript_update' }>) {
		const call = this.#calls.get(event.call_id);
		if (!call) return;

		const content = event.message.message || '';
		const placement = resolveTurnPlacement(
			call.messages,
			{
				speaker: event.message.speaker,
				content,
				interrupted: event.message.interrupted,
				sequence: event.message.sequence,
				updated_at: event.message.updated_at
			},
			Boolean(event.message.replaces_open_turn),
			(row) => row
		);
		if (placement.action === 'drop') return;

		if (placement.action === 'replace') {
			const messages = [...call.messages];
			messages[placement.index] = {
				...messages[placement.index],
				content,
				interrupted: Boolean(event.message.interrupted),
				updated_at: event.message.updated_at
			};
			this.#calls.set(event.call_id, { ...call, messages });
			return;
		}

		const newMessage: LiveTranscriptMessage = {
			speaker: event.message.speaker as SpeakerType,
			kind: event.message.kind ?? MessageKind.SPEECH,
			content,
			interrupted: Boolean(event.message.interrupted),
			sequence: event.message.sequence ?? call.messages.reduce((max, row) => Math.max(max, row.sequence), -1) + 1,
			created_at: event.message.created_at ?? event.timestamp,
			updated_at: event.message.updated_at ?? null,
			audio_offset_ms: event.message.audio_offset_ms ?? null,
			action_outcome: event.message.action_outcome ?? null
		};

		this.#calls.set(event.call_id, {
			...call,
			messages: [...call.messages, newMessage]
		});
	}

	#onCallEnded(event: Extract<WebSocketEvent, { type: 'call_ended' }>) {
		const call = this.#calls.get(event.call_id);
		if (!call) return;

		this.#calls.set(event.call_id, {
			...call,
			status: event.data.status || CallStatus.COMPLETED,
			duration: event.data.duration ?? call.duration,
			billed_cost: event.data.billed_cost ?? call.billed_cost,
			currency: event.data.currency ?? call.currency,
			error: event.data.error || call.error
		});

		const timeoutId = setTimeout(() => {
			this.#removalTimeouts.delete(timeoutId);
			this.#refreshGeneration++;
			this.#calls.delete(event.call_id);
		}, COMPLETED_CALL_REMOVAL_DELAY_MS);
		this.#removalTimeouts.add(timeoutId);
	}

	#onActiveCalls(event: Extract<WebSocketEvent, { type: 'active_calls' }>) {
		for (const data of event.calls) {
			const rawMessages = (data.messages as Array<{ speaker: string; kind: string; message: string }>) || [];
			this.#acceptSnapshot({
				id: data.call_id,
				calledNumber:
					callCounterparty({
						direction: (data.direction as string) || CallDirection.OUTGOING,
						called_number: (data.called_number as string) || '',
						outgoing_number: data.outgoing_number as string | null | undefined
					}) || m.common_unknown(),
				direction: (data.direction as string) || CallDirection.OUTGOING,
				status: (data.status as string) || CallStatus.PROCESSING,
				startTime: data.started_at ? parseUTCDate(data.started_at as string) : new Date(event.timestamp),
				messages: rawMessages.map(toLiveMessage)
			});
		}
	}
}

export const liveCalls = new LiveCallsStore();
