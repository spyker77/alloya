import { MOOD_CURVE_TAIL_THRESHOLD, Speaker, type SpeakerType } from '$lib/constants';
import type { MoodPointResponse as MoodPoint } from '$lib/api/generated';
import { parseUTCDate } from '$lib/utils/format';

/**
 * Returns true for conversation-participant messages (caller/assistant),
 * false for system/tool messages. Single source of truth for the filter
 * used by transcript rendering, offset computation, and message counts.
 */
export function isConversationMessage(message: { speaker: SpeakerType }): boolean {
	return message.speaker === Speaker.CALLER || message.speaker === Speaker.ASSISTANT;
}

const WHISPER_PREFIX = '[WHISPER] ';

/** Returns true for system messages that carry a supervisor whisper instruction. */
export function isWhisperMessage(message: { speaker: SpeakerType; content: string }): boolean {
	return message.speaker === Speaker.SYSTEM && message.content.startsWith(WHISPER_PREFIX);
}

/** Strips the `[WHISPER] ` prefix and returns the human-readable instruction text. */
export function getWhisperText(message: { content: string }): string {
	return message.content.startsWith(WHISPER_PREFIX) ? message.content.slice(WHISPER_PREFIX.length) : message.content;
}

export interface MessageOffset {
	index: number;
	offsetSeconds: number;
}

/**
 * Compute audio offset for a message from wall-clock timestamps.
 * Fallback used when backend-provided audio_offset_ms is not available.
 *
 * Uses precise wallclock duration (from started_at/ended_at) to avoid
 * integer-truncation drift that occurs when using the stored `duration` field.
 */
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

/**
 * Build offset array for all conversation messages.
 * Prefers backend-provided audio_offset_ms (recording position in ms),
 * falling back to wall-clock estimation for older messages without it.
 *
 * @param callEndedAt - ISO string of call end time; used with callStartedAt
 *   to compute precise wallclock duration for the scale factor (avoids
 *   integer-truncation error from the stored `duration` field).
 */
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

/**
 * Find the active message index for a given playback time
 * (last message whose offset <= currentTime).
 * Returns -1 if no message is active.
 */
export function findActiveMessageIndex(offsets: MessageOffset[], currentTime: number): number {
	let active = -1;
	for (let i = 0; i < offsets.length; i++) {
		if (offsets[i].offsetSeconds <= currentTime) active = i;
		else break;
	}
	return active;
}

/**
 * Build synced mood curve data: maps each mood point to a 0–1 fraction via `toFraction`,
 * enforces monotonically increasing fractions, and extends the curve to cover
 * the full [0, 1] range when needed.
 *
 * Used by the call detail page (audio-time fractions) and DemoCallDialog
 * (index-based fractions).
 */
export function buildMoodSyncData(
	points: MoodPoint[],
	toFraction: (point: MoodPoint, index: number) => number
): { points: MoodPoint[]; fractions: number[] } | undefined {
	if (points.length === 0) return undefined;

	const fracs = points.map((p, i) => toFraction(p, i));
	const pts = [...points];

	// Force monotonically increasing: when two points share the same fraction
	// (e.g. multi-part caller turns with identical audio_offset_ms), nudge the
	// later one forward so the curve doesn't zigzag vertically.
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
