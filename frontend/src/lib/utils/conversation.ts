import { MOOD_CURVE_TAIL_THRESHOLD, Speaker, type SpeakerType } from '$lib/constants';
import type { MoodPointResponse as MoodPoint } from '$lib/api/generated';
import { parseUTCDate } from '$lib/utils/format';

export function isConversationMessage(message: { speaker: SpeakerType }): boolean {
	return message.speaker === Speaker.CALLER || message.speaker === Speaker.ASSISTANT;
}

export type CallEndState = { kind: 'ended' } | { kind: 'disconnected'; reason: string } | null;

export function resolveEndState(
	current: CallEndState,
	closeCode: number,
	wasConnected: boolean,
	userInitiated: boolean,
	fallbackReason: string
): CallEndState {
	if (current !== null) return current; // call_ended already decided; a later close must not relabel it
	if (!wasConnected || userInitiated) return null;
	return closeCode === 1000 ? { kind: 'ended' } : { kind: 'disconnected', reason: fallbackReason };
}

export type TranscriptAction = 'skip' | 'replace' | 'append';

export function transcriptAction(
	lastSpeaker: string | undefined,
	lastText: string | undefined,
	speaker: string,
	text: string
): TranscriptAction {
	if (lastText === undefined || lastSpeaker !== speaker) return 'append';
	if (text === lastText) return 'skip';
	if (text.startsWith(lastText)) return 'replace';
	return 'append';
}

const WHISPER_PREFIX = '[WHISPER] ';

export function isWhisperMessage(message: { speaker: SpeakerType; content: string }): boolean {
	return message.speaker === Speaker.SYSTEM && message.content.startsWith(WHISPER_PREFIX);
}

export function getWhisperText(message: { content: string }): string {
	return message.content.startsWith(WHISPER_PREFIX) ? message.content.slice(WHISPER_PREFIX.length) : message.content;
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
	// Precise wallclock duration from ISO timestamps (float seconds).
	const wallclockDuration =
		callEndedAt !== null
			? (parseUTCDate(callEndedAt).getTime() - parseUTCDate(callStartedAt).getTime()) / 1000
			: recordingDuration; // if no ended_at, assume recording ≈ call length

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
	const pts = [...points];

	for (let i = 1; i < fracs.length; i++) {
		if (fracs[i] <= fracs[i - 1]) {
			fracs[i] = fracs[i - 1] + 0.001;
		}
	}

	// Extend curve to cover start.
	if (fracs[0] > 0.01) {
		fracs.unshift(0);
		pts.unshift({ score: pts[0].score, caller_turn_index: pts[0].caller_turn_index });
	}

	// Extend curve to cover end.
	if (fracs[fracs.length - 1] < MOOD_CURVE_TAIL_THRESHOLD) {
		fracs.push(1.0);
		const last = pts[pts.length - 1];
		pts.push({ score: last.score, caller_turn_index: last.caller_turn_index });
	}

	return { points: pts, fractions: fracs };
}
