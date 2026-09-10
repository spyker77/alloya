import {
	CallDirection,
	MessageKind,
	Speaker,
	WS_CLOSE_AUTH_FAILED,
	WS_CLOSE_BILLING_BLOCKED,
	WS_CLOSE_CALL_NOT_ACTIVE,
	WS_CLOSE_NOT_FOUND,
	type SpeakerType
} from '$lib/constants';
import type { ActionOutcome, MoodPointResponse as MoodPoint } from '$lib/api/generated';
import { parseUTCDate } from '$lib/utils/format';

type CallNumbers = { direction: string; called_number: string; outgoing_number?: string | null };

export function callCounterparty(call: CallNumbers): string {
	if (call.direction === CallDirection.OUTGOING) return call.called_number;
	return call.outgoing_number || call.called_number;
}

export function callOwnNumber(call: CallNumbers): string | null {
	if (call.direction === CallDirection.OUTGOING) return call.outgoing_number || null;
	return call.called_number;
}

export function isConversationMessage(message: { speaker: SpeakerType }): boolean {
	return (
		message.speaker === Speaker.CALLER || message.speaker === Speaker.ASSISTANT || message.speaker === Speaker.OPERATOR
	);
}

export function speakerRole(speaker: SpeakerType): 'caller' | 'operator' | 'assistant' {
	if (speaker === Speaker.CALLER) return 'caller';
	if (speaker === Speaker.OPERATOR) return 'operator';
	return 'assistant';
}

export type CallEndState = { kind: 'ended' } | { kind: 'disconnected'; reason: string; retryable: boolean } | null;

const NON_RETRYABLE_CLOSE_CODES = new Set<number>([
	WS_CLOSE_AUTH_FAILED,
	WS_CLOSE_BILLING_BLOCKED,
	WS_CLOSE_NOT_FOUND,
	WS_CLOSE_CALL_NOT_ACTIVE
]);

export function isRetryableCloseCode(closeCode: number): boolean {
	return !NON_RETRYABLE_CLOSE_CODES.has(closeCode);
}

export function resolveEndState(
	current: CallEndState,
	closeCode: number,
	sessionEstablished: boolean,
	userInitiated: boolean,
	fallbackReason: string
): CallEndState {
	if (current !== null) return current;
	if (userInitiated) return null;
	if (closeCode === 1000) return sessionEstablished ? { kind: 'ended' } : null;
	return { kind: 'disconnected', reason: fallbackReason, retryable: isRetryableCloseCode(closeCode) };
}

export function ownTurnIndex(messages: Array<{ speaker: string; kind: string }>, speaker: string): number {
	for (let i = messages.length - 1; i >= 0; i--) {
		if (messages[i].kind === MessageKind.HANDOVER) return -1;
		if (messages[i].speaker === speaker) return i;
	}
	return -1;
}

export type TurnPlacement = { action: 'drop' } | { action: 'append' } | { action: 'replace'; index: number };

function turnRevision(value: string | null | undefined): string | null {
	if (!value) return null;
	const parts = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,6}))?(Z|[+-]\d{2}:\d{2})?$/.exec(value);
	if (!parts) return null;
	const date = parseUTCDate(value);
	if (!Number.isFinite(date.getTime())) return null;
	return `${date.toISOString().slice(0, 19)}.${(parts[2] ?? '').padEnd(6, '0')}Z`;
}

export function resolveTurnPlacement<T>(
	messages: T[],
	incoming: { speaker: string; content: string; sequence?: number | null; updated_at?: string | null },
	replacesOpenTurn: boolean,
	read: (row: T) => {
		speaker: string;
		content: string;
		kind?: string;
		sequence?: number | null;
		updated_at?: string | null;
	}
): TurnPlacement {
	const rows = messages.map(read);
	function placeAt(index: number): TurnPlacement {
		if (index < 0) return { action: 'append' };
		const current = rows[index];
		if (current.speaker !== incoming.speaker) return { action: 'drop' };
		const currentRevision = turnRevision(current.updated_at);
		const incomingRevision = turnRevision(incoming.updated_at);
		if (currentRevision && (!incomingRevision || incomingRevision <= currentRevision)) return { action: 'drop' };
		if (!incomingRevision && current.content === incoming.content) {
			return { action: 'drop' };
		}
		return { action: 'replace', index };
	}
	if (incoming.sequence !== null && incoming.sequence !== undefined) {
		return placeAt(rows.findIndex((row) => row.sequence === incoming.sequence));
	}
	const last = rows[rows.length - 1];
	if (last && last.speaker === incoming.speaker && last.content === incoming.content) return placeAt(rows.length - 1);
	if (!replacesOpenTurn) return { action: 'append' };
	const index = ownTurnIndex(
		rows.map((row) => ({ speaker: row.speaker, kind: row.kind ?? '' })),
		incoming.speaker
	);
	return placeAt(index);
}

export interface GroupPosition {
	isFirstInGroup: boolean;
	isLastInGroup: boolean;
}

export function groupPositions<T>(rows: T[], speakerOf: (row: T) => string | null): GroupPosition[] {
	const positions: GroupPosition[] = rows.map(() => ({ isFirstInGroup: false, isLastInGroup: false }));
	let previous: string | null = null;
	for (let i = 0; i < rows.length; i++) {
		const speaker = speakerOf(rows[i]);
		if (speaker === null) continue;
		positions[i].isFirstInGroup = previous !== speaker;
		previous = speaker;
	}
	let next: string | null = null;
	for (let i = rows.length - 1; i >= 0; i--) {
		const speaker = speakerOf(rows[i]);
		if (speaker === null) continue;
		positions[i].isLastInGroup = next !== speaker;
		next = speaker;
	}
	return positions;
}

const HANDOVER_VARIANT_BY_KIND = {
	[MessageKind.HANDOVER]: 'human',
	[MessageKind.HANDOFF]: 'teammate',
	[MessageKind.HANDOVER_FAILED]: 'failed'
} as const;

export type HandoverVariant = (typeof HANDOVER_VARIANT_BY_KIND)[keyof typeof HANDOVER_VARIANT_BY_KIND];

const LEGACY_WHISPER_TAG = '[WHISPER] ';

export function stripLegacyWhisperTag(content: string): string {
	return content.startsWith(LEGACY_WHISPER_TAG) ? content.slice(LEGACY_WHISPER_TAG.length) : content;
}

export function isWhisperMessage(message: { kind: string }): boolean {
	return message.kind === MessageKind.WHISPER;
}

export function parseHandover(message: {
	kind: string;
	content: string;
}): { variant: HandoverVariant; target: string } | null {
	const variant = HANDOVER_VARIANT_BY_KIND[message.kind as keyof typeof HANDOVER_VARIANT_BY_KIND];
	return variant ? { variant, target: message.content } : null;
}

export function isDisplayableMessage(message: { speaker: SpeakerType; kind: string }): boolean {
	if (message.kind === MessageKind.INTERNAL) return false;
	if (message.kind === MessageKind.SPEECH) return isConversationMessage(message);
	return true;
}

export type TranscriptRow =
	| { kind: 'whisper'; key: number; whisperText: string }
	| { kind: 'action'; key: number; outcome: ActionOutcome }
	| { kind: 'handover'; key: number; variant: HandoverVariant; target: string }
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
			assistantName: string | null;
	  };

export function buildTranscriptRows(
	messages: Array<{
		speaker: string;
		kind: string;
		content: string;
		sequence: number;
		created_at: string;
		action_outcome?: ActionOutcome | null;
	}>,
	initialAssistantName: string | null = null
): TranscriptRow[] {
	const rows: TranscriptRow[] = messages
		.filter((msg) => isDisplayableMessage({ speaker: msg.speaker as SpeakerType, kind: msg.kind }))
		.filter((msg) => msg.kind !== MessageKind.ACTION || Boolean(msg.action_outcome))
		.map((msg, index) => {
			if (msg.kind === MessageKind.ACTION && msg.action_outcome)
				return { kind: 'action', key: msg.sequence, outcome: msg.action_outcome };
			if (isWhisperMessage(msg)) {
				return { kind: 'whisper', key: msg.sequence, whisperText: stripLegacyWhisperTag(msg.content) };
			}
			const handover = parseHandover(msg);
			if (handover) {
				return { kind: 'handover', key: msg.sequence, variant: handover.variant, target: handover.target };
			}
			return {
				kind: 'message',
				key: msg.sequence,
				index,
				content: msg.content,
				speaker: msg.speaker as SpeakerType,
				createdAt: msg.created_at,
				convIndex: -1,
				isFirstInGroup: false,
				isLastInGroup: false,
				assistantName: null
			};
		});
	const positions = groupPositions(rows, (row) =>
		row.kind === 'message' ? row.speaker : row.kind === MessageKind.HANDOVER ? `boundary:${row.key}` : null
	);
	let convIndex = -1;
	let assistantName = initialAssistantName;
	for (const [i, row] of rows.entries()) {
		if (row.kind === MessageKind.HANDOVER && row.variant === 'teammate') assistantName = row.target;
		if (row.kind !== 'message') continue;
		row.assistantName = row.speaker === Speaker.ASSISTANT ? assistantName : null;
		row.convIndex = ++convIndex;
		row.isFirstInGroup = positions[i].isFirstInGroup;
		row.isLastInGroup = positions[i].isLastInGroup;
	}
	return rows;
}

export interface MessageOffset {
	index: number;
	offsetSeconds: number;
}

export function computeMessageOffset(
	messageCreatedAt: string,
	callStartedAt: string,
	wallclockDuration: number,
	recordingDuration: number
): number {
	const rawOffset = (parseUTCDate(messageCreatedAt).getTime() - parseUTCDate(callStartedAt).getTime()) / 1000;
	const scale = wallclockDuration > 0 ? recordingDuration / wallclockDuration : 1;
	return Math.max(0, Math.min(rawOffset * scale, recordingDuration));
}

export function computeAllOffsets(
	messages: Array<{ created_at: string; audio_offset_ms?: number | null }>,
	callStartedAt: string,
	callEndedAt: string | null,
	recordingDuration: number
): MessageOffset[] {
	const wallclockDuration =
		callEndedAt !== null
			? (parseUTCDate(callEndedAt).getTime() - parseUTCDate(callStartedAt).getTime()) / 1000
			: recordingDuration;

	return messages.map((msg, index) => ({
		index,
		offsetSeconds:
			msg.audio_offset_ms !== undefined && msg.audio_offset_ms !== null
				? msg.audio_offset_ms / 1000
				: computeMessageOffset(msg.created_at, callStartedAt, wallclockDuration, recordingDuration)
	}));
}

export function findActiveMessageIndex(offsets: MessageOffset[], currentTime: number): number {
	let active = -1;
	for (let i = 0; i < offsets.length; i++) {
		if (offsets[i].offsetSeconds <= currentTime) active = i;
		else break;
	}
	return active;
}

export function buildMoodSyncData(
	points: MoodPoint[],
	toFraction: (point: MoodPoint, index: number) => number
): { points: MoodPoint[]; fractions: number[] } | undefined {
	if (points.length === 0) return undefined;

	const fracs = points.map((p, i) => toFraction(p, i));

	for (let i = 1; i < fracs.length; i++) {
		if (fracs[i] <= fracs[i - 1]) {
			fracs[i] = fracs[i - 1] + 0.001;
		}
	}

	return { points, fractions: fracs };
}
