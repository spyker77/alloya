import { describe, it, expect } from 'vitest';
import { isCommandPaletteShortcut, isSidebarShortcut, isTypingTarget } from '#lib/utils/shortcuts.js';

type Chord = Partial<{
	key: string;
	code: string;
	metaKey: boolean;
	ctrlKey: boolean;
	altKey: boolean;
	shiftKey: boolean;
	repeat: boolean;
}>;

function press(chord: Chord, target?: EventTarget): KeyboardEvent {
	const event = new KeyboardEvent('keydown', { key: '', code: '', ...chord });
	if (target) Object.defineProperty(event, 'target', { value: target });
	return event;
}

function element(tag: string, contentEditable = false): HTMLElement {
	const node = document.createElement(tag);
	if (contentEditable) Object.defineProperty(node, 'isContentEditable', { value: true });
	return node;
}

describe('isSidebarShortcut', () => {
	it('fires on Cmd+B and Ctrl+B', () => {
		expect(isSidebarShortcut(press({ key: 'b', code: 'KeyB', metaKey: true }))).toBe(true);
		expect(isSidebarShortcut(press({ key: 'b', code: 'KeyB', ctrlKey: true }))).toBe(true);
	});

	it('fires on a Cyrillic layout, where the B key produces и', () => {
		expect(isSidebarShortcut(press({ key: 'и', code: 'KeyB', metaKey: true }))).toBe(true);
	});

	it('fires when the layout reports the letter but not the physical key', () => {
		expect(isSidebarShortcut(press({ key: 'B', code: '', metaKey: true }))).toBe(true);
	});

	it('ignores the chord without a modifier', () => {
		expect(isSidebarShortcut(press({ key: 'b', code: 'KeyB' }))).toBe(false);
	});

	it('ignores chords that carry Alt or Shift', () => {
		expect(isSidebarShortcut(press({ key: 'b', code: 'KeyB', metaKey: true, altKey: true }))).toBe(false);
		expect(isSidebarShortcut(press({ key: 'b', code: 'KeyB', metaKey: true, shiftKey: true }))).toBe(false);
	});

	it('ignores auto-repeat so a held key cannot flap the sidebar', () => {
		expect(isSidebarShortcut(press({ key: 'b', code: 'KeyB', metaKey: true, repeat: true }))).toBe(false);
	});

	it('ignores another letter on the same physical row', () => {
		expect(isSidebarShortcut(press({ key: 'n', code: 'KeyN', metaKey: true }))).toBe(false);
	});

	it('stands down while the caller is typing', () => {
		for (const tag of ['input', 'textarea', 'select']) {
			expect(isSidebarShortcut(press({ key: 'b', code: 'KeyB', metaKey: true }, element(tag)))).toBe(false);
		}
		expect(isSidebarShortcut(press({ key: 'b', code: 'KeyB', metaKey: true }, element('div', true)))).toBe(false);
	});

	it('still fires over ordinary page content', () => {
		expect(isSidebarShortcut(press({ key: 'b', code: 'KeyB', metaKey: true }, element('div')))).toBe(true);
	});
});

describe('isCommandPaletteShortcut', () => {
	it('fires on Cmd+K and Ctrl+K', () => {
		expect(isCommandPaletteShortcut(press({ key: 'k', code: 'KeyK', metaKey: true }))).toBe(true);
		expect(isCommandPaletteShortcut(press({ key: 'k', code: 'KeyK', ctrlKey: true }))).toBe(true);
	});

	it('fires on a Cyrillic layout, where the K key produces л', () => {
		expect(isCommandPaletteShortcut(press({ key: 'л', code: 'KeyK', metaKey: true }))).toBe(true);
	});

	it('keeps opening from inside a text field, unlike the sidebar chord', () => {
		expect(isCommandPaletteShortcut(press({ key: 'k', code: 'KeyK', metaKey: true }, element('input')))).toBe(true);
	});

	it('ignores plain K, another letter and Escape', () => {
		expect(isCommandPaletteShortcut(press({ key: 'k', code: 'KeyK' }))).toBe(false);
		expect(isCommandPaletteShortcut(press({ key: 'j', code: 'KeyJ', metaKey: true }))).toBe(false);
		expect(isCommandPaletteShortcut(press({ key: 'Escape', code: 'Escape' }))).toBe(false);
	});

	it('does not answer the sidebar chord', () => {
		expect(isCommandPaletteShortcut(press({ key: 'b', code: 'KeyB', metaKey: true }))).toBe(false);
	});
});

describe('isTypingTarget', () => {
	it('is false for nothing and for plain content', () => {
		expect(isTypingTarget(null)).toBe(false);
		expect(isTypingTarget(element('div'))).toBe(false);
	});

	it('is true for the fields a caller types into', () => {
		expect(isTypingTarget(element('input'))).toBe(true);
		expect(isTypingTarget(element('textarea'))).toBe(true);
		expect(isTypingTarget(element('div', true))).toBe(true);
	});
});
