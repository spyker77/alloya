export const CALL_MOMENT_PARAM = 't';

export function isPlainCallNavigation(event: MouseEvent | KeyboardEvent): boolean {
	if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return false;
	return event instanceof MouseEvent ? event.button === 0 : event.key === 'Enter' || event.key === ' ';
}

interface MatchLike {
	field?: string;
	audio_offset_ms?: number | null;
}

export function callDetailHref(call: { id: string; match?: MatchLike | null }): string {
	const base = `/dashboard/calls/${call.id}`;
	const match = call.match;
	if (match?.field === 'transcript' && typeof match.audio_offset_ms === 'number') {
		return `${base}?${CALL_MOMENT_PARAM}=${match.audio_offset_ms}`;
	}
	return base;
}

export function findMessageIndexByOffset(messages: MatchLike[], targetMs: number): number {
	if (!Number.isFinite(targetMs)) return -1;
	return messages.findIndex((msg) => msg.audio_offset_ms === targetMs);
}
