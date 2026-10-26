import {
	CallDirection,
	MessageKind,
	Speaker,
	WS_CLOSE_AUTH_FAILED,
	WS_CLOSE_BILLING_BLOCKED,
	WS_CLOSE_CALL_NOT_ACTIVE,
	WS_CLOSE_NOT_FOUND,
	type SpeakerType
} from '#lib/constants.js';
import type { ActionOutcome, MoodPointResponse as MoodPoint } from '#lib/api/generated/index.js';
import { parseUTCDate } from '#lib/utils/format.js';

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

export function isConversationTurn(message: { speaker: SpeakerType; kind: string }): boolean {
	return message.kind === MessageKind.SPEECH && isConversationMessage(message);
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

export type PlacementView = {
	speaker: string;
	content: string;
	interrupted?: boolean;
	kind?: string;
	sequence?: number | null;
	updated_at?: string | null;
};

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
	incoming: PlacementView,
	replacesOpenTurn: boolean,
	read: (row: T) => PlacementView
): TurnPlacement {
	const rows = messages.map(read);
	function placeAt(index: number): TurnPlacement {
		if (index < 0) return { action: 'append' };
		const current = rows[index];
		if (current.speaker !== incoming.speaker) return { action: 'drop' };
		const currentRevision = turnRevision(current.updated_at);
		const incomingRevision = turnRevision(incoming.updated_at);
		if (currentRevision && (!incomingRevision || incomingRevision <= currentRevision)) return { action: 'drop' };
		if (
			!incomingRevision &&
			current.content === incoming.content &&
			Boolean(current.interrupted) === Boolean(incoming.interrupted)
		) {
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

export function insertBySequence<T>(rows: T[], row: T, sequenceOf: (row: T) => number | null | undefined): T[] {
	const sequence = sequenceOf(row);
	if (sequence === null || sequence === undefined) return [...rows, row];
	const index = rows.findIndex((current) => {
		const other = sequenceOf(current);
		return other !== null && other !== undefined && other > sequence;
	});
	return index < 0 ? [...rows, row] : [...rows.slice(0, index), row, ...rows.slice(index)];
}

export function mergeTranscriptRow<T>(
	rows: T[],
	incoming: PlacementView,
	replacesOpenTurn: boolean,
	read: (row: T) => PlacementView,
	created: T,
	revise: (current: T) => T
): T[] {
	const placement = resolveTurnPlacement(rows, incoming, replacesOpenTurn, read);
	if (placement.action === 'drop') return rows;
	if (placement.action === 'replace') return rows.map((row, i) => (i === placement.index ? revise(row) : row));
	return insertBySequence(rows, created, (row) => read(row).sequence);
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
	| { kind: 'action'; key: number; outcome: ActionOutcome | null }
	| { kind: 'handover'; key: number; variant: HandoverVariant; target: string }
	| {
			kind: 'message';
			key: number;
			index: number;
			content: string;
			interrupted: boolean;
			speaker: SpeakerType;
			createdAt: string;
			convIndex: number;
			isFirstInGroup: boolean;
			isLastInGroup: boolean;
	  };

export function buildTranscriptRows(
	messages: Array<{
		speaker: string;
		kind: string;
		content: string;
		interrupted?: boolean;
		sequence: number;
		created_at: string;
		action_outcome?: ActionOutcome | null;
	}>
): TranscriptRow[] {
	const rows: TranscriptRow[] = [];
	for (const msg of messages) {
		if (msg.kind === MessageKind.ACTION) {
			rows.push({ kind: 'action', key: msg.sequence, outcome: msg.action_outcome ?? null });
			continue;
		}
		if (isWhisperMessage(msg)) {
			rows.push({ kind: 'whisper', key: msg.sequence, whisperText: stripLegacyWhisperTag(msg.content) });
			continue;
		}
		const handover = parseHandover(msg);
		if (handover) {
			rows.push({ kind: 'handover', key: msg.sequence, variant: handover.variant, target: handover.target });
			continue;
		}
		if (!isConversationTurn({ speaker: msg.speaker as SpeakerType, kind: msg.kind })) continue;
		rows.push({
			kind: 'message',
			key: msg.sequence,
			index: rows.length,
			content: msg.content,
			interrupted: Boolean(msg.interrupted),
			speaker: msg.speaker as SpeakerType,
			createdAt: msg.created_at,
			convIndex: -1,
			isFirstInGroup: false,
			isLastInGroup: false
		});
	}
	const positions = groupPositions(rows, (row) =>
		row.kind === 'message' ? row.speaker : row.kind === MessageKind.HANDOVER ? `boundary:${row.key}` : null
	);
	let convIndex = -1;
	for (const [i, row] of rows.entries()) {
		if (row.kind !== 'message') continue;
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

	const mapped = points
		.map((point, index) => ({ point, fraction: toFraction(point, index) }))
		.filter(({ fraction }) => Number.isFinite(fraction) && fraction >= 0 && fraction <= 1)
		.sort((a, b) => a.fraction - b.fraction);
	if (!mapped.length) return undefined;
	return { points: mapped.map(({ point }) => point), fractions: mapped.map(({ fraction }) => fraction) };
}
