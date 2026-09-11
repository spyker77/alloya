export const TYPING_TAGS = new Set(['INPUT', 'TEXTAREA', 'SELECT']);

export function isTypingTarget(target: EventTarget | null): boolean {
	const element = target as HTMLElement | null;
	if (!element || typeof element.tagName !== 'string') return false;
	return TYPING_TAGS.has(element.tagName) || element.isContentEditable === true;
}

function isChord(event: KeyboardEvent, letter: string): boolean {
	if (!(event.metaKey || event.ctrlKey) || event.altKey || event.shiftKey || event.repeat) return false;
	return event.key.toLowerCase() === letter || event.code === `Key${letter.toUpperCase()}`;
}

export function isCommandPaletteShortcut(event: KeyboardEvent): boolean {
	return isChord(event, 'k');
}

export function isSidebarShortcut(event: KeyboardEvent): boolean {
	return isChord(event, 'b') && !isTypingTarget(event.target);
}
